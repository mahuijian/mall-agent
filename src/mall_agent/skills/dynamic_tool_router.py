"""大规模 MCP 工具动态检索与按轮绑定路由器（升级替代静态硬编码 TOOL_SHARDS）。"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import logging
import re
from typing import Any, Sequence

import jieba
import numpy as np
from langchain_core.tools import BaseTool

from mall_agent.skills.skill_registry import SkillRegistry

logger = logging.getLogger(__name__)

# 高危写操作识别规则：名称前缀或描述含【高危写操作】标记的工具，严格限制在 order_agent 域！
_MUTATING_NAME_PREFIXES = (
    "create_",
    "cancel_",
    "update_",
    "delete_",
    "sync_",
    "apply_",
    "rollback_",
    "freeze_",
    "hold_",
)
_KNOWLEDGE_TOOL_NAMES = {"search_knowledge_base", "read_full_section"}
_TOKEN_RE = re.compile(r"[a-z0-9_]+|[\u4e00-\u9fa5]+")


@dataclass(slots=True)
class ToolCatalogEntry:
    tool: BaseTool
    server_name: str
    is_mutating: bool
    tags: set[str]
    lexical_tokens: set[str]
    dense_vec: np.ndarray | None = None


def _tokenize_for_tool_search(text: str) -> set[str]:
    """结合英文标识符切分 + jieba 搜索引擎模式分词（延续 Day 2 分词思路）。"""
    lowered = text.lower()
    tokens: set[str] = set()
    # 1. 保留完整下划线工具名片段（如 get_payment_gateway_logs -> payment, gateway, logs）
    for word in re.findall(r"[a-z0-9]+", lowered):
        if len(word) >= 2:
            tokens.add(word)
    # 2. 中文精确+搜索引擎切词
    for seg in jieba.cut_for_search(lowered):
        seg = seg.strip()
        if len(seg) >= 2 and _TOKEN_RE.fullmatch(seg):
            tokens.add(seg)
    return tokens


def infer_tool_tags_and_mutability(tool: BaseTool, server_name: str = "local") -> tuple[bool, set[str]]:
    """自动为从 t_mcp_server 动态拉取的远端 MCP 工具推导读写属性与业务标签。

    即使后台新注册了一个从未见过的 MCP Server（无需改代码），也能自动归入正确读写域并参与 Top-K 检索！
    """
    name_lower = tool.name.lower()
    desc = getattr(tool, "description", "") or ""
    meta = getattr(tool, "metadata", None) or {}

    # 1. 判定是否为写操作工具
    if "is_mutating" in meta:
        is_mutating = bool(meta["is_mutating"])
    else:
        is_mutating = (
            name_lower.startswith(_MUTATING_NAME_PREFIXES)
            or "高危写操作" in desc
            or "写操作" in desc
            or "资金流出" in desc
        )

    # 2. 推导领域标签（供 SKILL.md 的 tool_tags 批量挂载）
    tags: set[str] = set(meta.get("tags") or [])
    tags.add(f"mcp:{server_name}")
    suffix = "write" if is_mutating else "read"

    if any(k in name_lower or k in desc for k in ("order", "订单")):
        tags.add(f"order_{suffix}")
    if any(k in name_lower or k in desc for k in ("payment", "pay", "支付", "网关", "流水")):
        tags.add(f"payment_{suffix}")
    if any(k in name_lower or k in desc for k in ("refund", "退款")):
        tags.add(f"refund_{suffix}")
    if any(k in name_lower or k in desc for k in ("sql", "metrics", "监控", "指标")):
        tags.update({"ops_sql", "metrics"})
    if any(k in name_lower or k in desc for k in ("risk", "风控")):
        tags.add(f"risk_{suffix}")

    return is_mutating, tags


class DynamicToolRouter:
    """🔵 L3 百级原子工具动态检索与绑定路由器。

    支持：
    1. 子 Agent 读写域硬隔离（knowledge_agent / data_agent 绝不会暴露写操作工具）；
    2. 已激活 SKILL.md 的 required_tools 与 tool_tags 确定性保底挂载；
    3. 词汇重叠 + 可选 bge-m3 稠密向量的 RRF (Reciprocal Rank Fusion) Top-K 动态筛选。
    """

    def __init__(
        self,
        all_tools: Sequence[BaseTool],
        skill_registry: SkillRegistry,
        *,
        embed_model: Any | None = None,  # 可直接传入 main.py 里已预热的 SentenceTransformer(bge-m3)!
    ) -> None:
        self._registry = skill_registry
        self._embed_model = embed_model
        self._catalog: dict[str, ToolCatalogEntry] = {}
        self._build_catalog(all_tools)

    def _build_catalog(self, tools: Sequence[BaseTool]) -> None:
        corpus_texts: list[str] = []
        ordered_names: list[str] = []

        for t in tools:
            meta = getattr(t, "metadata", None) or {}
            server_name = str(meta.get("mcp_server") or "local")
            is_mutating, tags = infer_tool_tags_and_mutability(t, server_name)
            doc_text = f"{t.name} {getattr(t, 'description', '')} {' '.join(sorted(tags))}"

            self._catalog[t.name] = ToolCatalogEntry(
                tool=t,
                server_name=server_name,
                is_mutating=is_mutating,
                tags=tags,
                lexical_tokens=_tokenize_for_tool_search(doc_text),
            )
            ordered_names.append(t.name)
            corpus_texts.append(doc_text)

        # 若传入了项目中已加载的单例 bge-m3 模型，启动时一次性离线预计算全部工具向量（100个工具仅需几十毫秒）
        if self._embed_model is not None and corpus_texts:
            vecs = self._embed_model.encode(corpus_texts, normalize_embeddings=True)
            for name, vec in zip(ordered_names, vecs, strict=True):
                self._catalog[name].dense_vec = np.asarray(vec, dtype=np.float32)

        logger.info("DynamicToolRouter 已纳管 %d 个工具（支持 RRF 动态 Top-K 绑定）", len(self._catalog))

    @property
    def total_tools_count(self) -> int:
        return len(self._catalog)

    def get_tool(self, name: str) -> BaseTool | None:
        entry = self._catalog.get(name)
        return entry.tool if entry else None

    def _allowed_for_agent(self, agent_name: str, entry: ToolCatalogEntry) -> bool:
        """子 Agent 职责与读写权限硬边界（纵深防御第一关）。"""
        t_name = entry.tool.name
        if agent_name == "knowledge_agent":
            return t_name in _KNOWLEDGE_TOOL_NAMES
        if agent_name == "data_agent":
            # 数据分析专员：可检索所有非知识库类的【只读】MCP 工具，严禁接触写工具！
            return (not entry.is_mutating) and (t_name not in _KNOWLEDGE_TOOL_NAMES)
        if agent_name == "order_agent":
            # 订单执行专员：只允许接触【写操作】工具（查单事实已由 data_agent 完成）
            return entry.is_mutating
        return not entry.is_mutating

    def select_tools_for_turn(
        self,
        *,
        agent_name: str,
        task_query: str,
        active_skills: Sequence[str],
        meta_tools: Sequence[BaseTool] = (),
        top_k: int = 4,
    ) -> list[BaseTool]:
        """计算当前推理轮次应当动态 bind_tools 的最小完备工具列表。"""
        # 1. 过滤出当前子 Agent 权限域内的候选池
        candidates = {
            name: entry
            for name, entry in self._catalog.items()
            if self._allowed_for_agent(agent_name, entry)
        }

        selected_names: list[str] = []

        # 2. 确定性通道：挂载所有已激活 SKILL.md 的 required_tools 与 tool_tags
        unlocked_tags: set[str] = set()
        for s_name in active_skills:
            s_meta = self._registry.get_metadata(s_name, agent_name=agent_name)
            if s_meta is None:
                continue
            unlocked_tags.update(s_meta.tool_tags)
            for req_tool in s_meta.required_tools:
                if req_tool in candidates and req_tool not in selected_names:
                    selected_names.append(req_tool)

        if unlocked_tags:
            for name, entry in sorted(candidates.items()):
                if (entry.tags & unlocked_tags) and name not in selected_names:
                    selected_names.append(name)

        # 3. 动态检索通道：Day 2 同款双路召回（关键词 + 向量） -> RRF 融合取 Top-K
        remaining = {k: v for k, v in candidates.items() if k not in selected_names}
        if remaining and top_k > 0:
            rankings: list[list[str]] = []

            # 路 A：关键词匹配排序
            q_tokens = _tokenize_for_tool_search(task_query)
            lex_hits = [
                (len(q_tokens & entry.lexical_tokens), name)
                for name, entry in remaining.items()
                if len(q_tokens & entry.lexical_tokens) > 0
            ]
            lex_hits.sort(key=lambda x: (-x[0], x[1]))
            if lex_hits:
                rankings.append([name for _, name in lex_hits])

            # 路 B：bge-m3 稠密向量余弦相似度排序（若启用）
            if self._embed_model is not None:
                q_vec = np.asarray(
                    self._embed_model.encode([task_query], normalize_embeddings=True)[0],
                    dtype=np.float32,
                )
                dense_hits = [
                    (float(np.dot(q_vec, entry.dense_vec)), name)
                    for name, entry in remaining.items()
                    if entry.dense_vec is not None
                ]
                dense_hits.sort(key=lambda x: (-x[0], x[1]))
                rankings.append([name for _, name in dense_hits])

            # RRF 倒数排名融合 (k=60)
            rrf_scores: dict[str, float] = defaultdict(float)
            for ranking in rankings:
                for rank, t_name in enumerate(ranking, start=1):
                    rrf_scores[t_name] += 1.0 / (60 + rank)

            fused_top = sorted(rrf_scores.items(), key=lambda x: (-x[1], x[0]))[:top_k]
            for t_name, _ in fused_top:
                selected_names.append(t_name)

            # 兜底：若关键词无任何重合且未启用向量模型，且池子本身很小(<=top_k)，安全暴露兜底工具
            if not selected_names and len(remaining) <= top_k:
                selected_names.extend(sorted(remaining.keys()))

        # ★ 按工具名字典序固定排列，保持工具 Schema 序列稳定，提升大模型缓存友好度
        business_tools = [candidates[n].tool for n in sorted(set(selected_names))]
        logger.debug(
            "工具路由完成 agent=%s active_skills=%s candidates=%d selected=%s",
            agent_name,
            list(active_skills),
            len(candidates),
            [t.name for t in business_tools],
        )
        return [*meta_tools, *business_tools]