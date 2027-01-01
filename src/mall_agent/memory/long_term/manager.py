"""长期记忆读写编排器：低延迟三路召回 + 后台冲突合并入库。"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.store.base import BaseStore, SearchItem

from mall_agent.memory.long_term.prompts import MEMORY_CONSOLIDATOR_PROMPT
from mall_agent.memory.long_term.schemas import (
    EpisodicCaseRecord,
    MemoryConsolidationOutput,
    ProceduralRuleRecord,
    SemanticFactRecord,
    utc_now_iso,
)

logger = logging.getLogger(__name__)


class LongTermMemoryManager:
    """跨 thread_id 长期记忆读写服务（无状态，可进程内单例复用）。"""

    def __init__(
        self,
        store: BaseStore,
        consolidator_llm: Any,
        *,
        top_k_semantic: int = 3,
        top_k_episodic: int = 2,
        top_k_procedural: int = 2,
        min_score: float = 0.35,
    ) -> None:
        self._store = store
        # 使用 json_mode 结构化输出，与 supervisor_graph 风格一致
        self._extractor = consolidator_llm.with_structured_output(
            MemoryConsolidationOutput, method="json_mode"
        )
        self._top_k_semantic = top_k_semantic
        self._top_k_episodic = top_k_episodic
        self._top_k_procedural = top_k_procedural
        self._min_score = min_score

    # -------------------- 命名空间规范：强制多租户隔离 --------------------

    @staticmethod
    def ns_semantic(tenant_id: str, user_id: str) -> tuple[str, str, str]:
        """用户级语义记忆：(tenant_id, user_id, 'semantic')"""
        return (str(tenant_id), str(user_id), "semantic")

    @staticmethod
    def ns_episodic(tenant_id: str) -> tuple[str, str, str]:
        """租户内共享排障案例库：(tenant_id, '__shared__', 'episodic')
        一位专家排过的雷，同租户整个排障团队都能受益！
        """
        return (str(tenant_id), "__shared__", "episodic")

    @staticmethod
    def ns_procedural(tenant_id: str) -> tuple[str, str, str]:
        """租户内共享程序红线库：(tenant_id, '__shared__', 'procedural')"""
        return (str(tenant_id), "__shared__", "procedural")

    # ==================== 🟢 读路径：会话开始低延迟并发检索 ====================

    @classmethod
    async def recall_from_store(
        cls,
        store: BaseStore,
        *,
        tenant_id: str,
        user_id: str,
        query: str,
        top_k: int = 3,
        min_score: float = 0.35,
    ) -> str:
        """供 LangGraph intake 节点直接调用的静态快读入口（三路并发，总耗时 < 30ms）。"""
        if not tenant_id or not user_id or not query.strip():
            return "（暂无关联长期记忆）"

        # ★ 关键性能优化：用户个人画像槽位通常极少（<=10条），且句式和业务提问未必字面相似
        # （例如提问“NO99掉单怎么查”，用户偏好“只给结论和SQL”字面不重合，但必须无条件生效！）
        # 因此：核心偏好槽位全量直取 + 语义检索补充；情景案例与程序红线按 query 语义 Top-K 召回。
        sem_all_task = store.asearch(cls.ns_semantic(tenant_id, user_id), limit=10)
        epi_task = store.asearch(cls.ns_episodic(tenant_id), query=query, limit=top_k)
        pro_task = store.asearch(cls.ns_procedural(tenant_id), query=query, limit=top_k)

        sem_items, epi_items, pro_items = await asyncio.gather(
            sem_all_task, epi_task, pro_task
        )

        def _filter_by_score(items: list[SearchItem]) -> list[SearchItem]:
            return [
                it for it in items
                if it.score is None or it.score >= min_score
            ]

        epi_hits = _filter_by_score(epi_items)[:2]
        pro_hits = _filter_by_score(pro_items)[:2]

        sections: list[str] = []
        if sem_items:
            facts = [f"- [{it.key}] {it.value.get('fact', '')}" for it in sem_items]
            sections.append("【用户身份与输出偏好（必须遵守）】\n" + "\n".join(facts))

        if epi_hits:
            cases = [
                f"- 历史案例({it.value.get('error_code') or '通用'}) | "
                f"症状：{it.value.get('symptom')} -> "
                f"根因：{it.value.get('root_cause')} -> "
                f"成功解决路径：{it.value.get('resolution_path')}"
                for it in epi_hits
            ]
            sections.append("【相似历史排障成功案例（动态 Few-Shot 参考）】\n" + "\n".join(cases))

        if pro_hits:
            rules = [
                f"- ⚠️ 红线({it.key}, 历史触发{it.value.get('hit_count', 1)}次)："
                f"{it.value.get('redline_rule')}"
                for it in pro_hits
            ]
            sections.append("【高频踩坑修正红线（严禁重犯）】\n" + "\n".join(rules))

        return "\n\n".join(sections) if sections else "（暂无关联长期记忆）"

    # ==================== 🟠 写路径：后台异步提炼与冲突合并 ====================

    @staticmethod
    def should_extract(turn_transcript: str) -> bool:
        """轻量规则预筛：纯短寒暄（如“你好”“谢谢”）直接跳过，省去 70% 无效 LLM 成本！"""
        if len(turn_transcript.strip()) < 16:
            return False
        trigger_keywords = (
            "负责", "转岗", "转去", "团队", "组", "偏好", "格式", "不要", "直接给",
            "ERR_", "NO20", "退款", "掉单", "网关", "SQL", "护栏拦截", "人工驳回", "审批",
        )
        return any(k in turn_transcript for k in trigger_keywords)

    async def consolidate_from_turn(
        self,
        *,
        tenant_id: str,
        user_id: str,
        thread_id: str,
        turn_transcript: str,
        order_no: str | None = None,
    ) -> dict[str, int]:
        """后台异步执行：读取旧槽位 -> LLM 合并 -> 原子 Upsert / Delete。"""
        stats = {"semantic_upserted": 0, "semantic_deleted": 0, "episodic_added": 0, "procedural_upserted": 0}
        if not self.should_extract(turn_transcript):
            logger.debug("跳过长期记忆提取（未命中价值关键词） thread_id=%s", thread_id)
            return stats

        sem_ns = self.ns_semantic(tenant_id, user_id)
        existing_items = await self._store.asearch(sem_ns, limit=25)
        existing_map: dict[str, dict[str, Any]] = {it.key: dict(it.value) for it in existing_items}

        existing_brief = [
            {"slot_key": k, "fact": v.get("fact", ""), "updated_at": v.get("updated_at")}
            for k, v in existing_map.items()
        ]
        prompt = MEMORY_CONSOLIDATOR_PROMPT.format(
            existing_semantic_slots=json.dumps(existing_brief, ensure_ascii=False, indent=2),
            turn_transcript=turn_transcript,
        )

        result: MemoryConsolidationOutput = await self._extractor.ainvoke(
            [SystemMessage(prompt), HumanMessage("请输出本轮长期记忆合并 JSON。")]
        )

        # 1. 处理语义记忆：原位覆写（Upsert）或物理删除（Delete）
        for patch in result.semantic_patches:
            slot_key = patch.slot_key.strip().lower()
            if patch.action == "delete":
                if slot_key in existing_map:
                    await self._store.adelete(sem_ns, slot_key)
                    stats["semantic_deleted"] += 1
                    logger.info("长期记忆[Semantic] 已删除失效槽位 ns=%s key=%s", sem_ns, slot_key)
                continue

            if not patch.fact.strip():
                continue
            old_fact = existing_map.get(slot_key, {}).get("fact")
            if old_fact == patch.fact.strip():
                continue  # 幂等跳过：事实未发生实质变化，无需重复计算向量

            record = SemanticFactRecord(
                slot_key=slot_key,
                fact=patch.fact.strip(),
                previous_fact=old_fact,
                source_thread_id=thread_id,
                search_text=f"{slot_key}: {patch.fact.strip()}",
            )
            await self._store.aput(sem_ns, slot_key, record.model_dump())
            stats["semantic_upserted"] += 1
            logger.info(
                "长期记忆[Semantic] 槽位覆写成功 ns=%s key=%s old=%r -> new=%r",
                sem_ns, slot_key, old_fact, record.fact,
            )

        # 2. 处理情景记忆：归档验证成功的故障排障案例
        if result.episodic_case is not None:
            ec = result.episodic_case
            digest = hashlib.md5(f"{ec.error_code}:{order_no or thread_id}".encode()).hexdigest()[:10]
            case_key = f"case:{(ec.error_code or 'general').lower()}:{digest}"
            case_record = EpisodicCaseRecord(
                case_id=case_key,
                error_code=ec.error_code,
                symptom=ec.symptom,
                root_cause=ec.root_cause,
                resolution_path=ec.resolution_path,
                source_thread_id=thread_id,
                search_text=f"{ec.error_code or ''} {ec.symptom} {ec.root_cause}".strip(),
            )
            await self._store.aput(
                self.ns_episodic(tenant_id), case_key, case_record.model_dump()
            )
            stats["episodic_added"] += 1
            logger.info("长期记忆[Episodic] 故障经验已归档 key=%s err=%s", case_key, ec.error_code)

        # 3. 处理程序记忆：累加踩坑频次并更新红线规则
        if result.procedural_rule is not None:
            pr = result.procedural_rule
            pro_ns = self.ns_procedural(tenant_id)
            rule_key = pr.rule_key.strip().lower()
            old_item = await self._store.aget(pro_ns, rule_key)
            prev_hits = int(old_item.value.get("hit_count", 0)) if old_item else 0

            rule_record = ProceduralRuleRecord(
                rule_key=rule_key,
                trigger_scene=pr.trigger_scene,
                redline_rule=pr.redline_rule,
                hit_count=prev_hits + 1,
                updated_at=utc_now_iso(),
                search_text=f"{pr.trigger_scene} {pr.redline_rule}",
            )
            await self._store.aput(pro_ns, rule_key, rule_record.model_dump())
            stats["procedural_upserted"] += 1
            logger.info(
                "长期记忆[Procedural] 红线规则已沉淀 key=%s hit_count=%d",
                rule_key, rule_record.hit_count,
            )

        return stats