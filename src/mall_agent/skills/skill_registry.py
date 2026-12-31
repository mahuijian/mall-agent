"""Agent Skills 注册中心：L1 元数据常驻内存 + L2 SOP 正文按需懒加载。"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml  # PyYAML (若未显式声明，uv add pyyaml；或由 langchain 间接依赖提供)

logger = logging.getLogger(__name__)

_FRONT_MATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*\n", re.DOTALL)


@dataclass(frozen=True, slots=True)
class SkillMetadata:
    """🟢 L1 极简技能元数据（常驻内存，故意不包含正文 body 以节省内存和防误注入）。

    【Java 类比】相当于 Spring 容器启动扫描出的 BeanDefinition（只存类名、Scope、Qualifier 标签），
    只有真正 getBean / load_skill 时才去实例化加载庞大字节码（Markdown SOP 正文）。
    """

    name: str
    description: str
    agent_scope: tuple[str, ...] = ()
    required_tools: tuple[str, ...] = ()
    tool_tags: tuple[str, ...] = ()
    file_path: Path = field(default_factory=Path)


class SkillRegistry:
    """本地 skills/<skill_name>/SKILL.md 扫描与按需加载器。"""

    def __init__(self, skills_dir: str | Path) -> None:
        self._skills_dir = Path(skills_dir)
        self._metas: dict[str, SkillMetadata] = {}
        self._body_cache: dict[str, str] = {}
        self.reload_index()

    @staticmethod
    def parse_skill_markdown(raw_text: str, source: Path) -> tuple[dict[str, Any], str]:
        match = _FRONT_MATTER_RE.match(raw_text)
        if not match:
            raise ValueError(f"技能文件缺少标准 YAML Front Matter (---): {source}")

        meta = yaml.safe_load(match.group(1)) or {}
        if not isinstance(meta, dict):
            raise ValueError(f"技能文件 YAML 头部格式非法: {source}")

        body = raw_text[match.end() :].strip()
        return meta, body

    def reload_index(self) -> None:
        """扫描 skills/*/SKILL.md，仅解析 YAML 元数据头驻留内存。"""
        self._metas.clear()
        self._body_cache.clear()

        if not self._skills_dir.is_dir():
            logger.warning("Skills 目录不存在，跳过技能加载: %s", self._skills_dir)
            return

        # ★ 必须使用 sorted 固定遍历顺序，保证拼接出的 L1 System Prompt 字节级稳定，不击穿 Prefix Cache！
        for md_path in sorted(self._skills_dir.glob("*/SKILL.md")):
            raw_text = md_path.read_text(encoding="utf-8")
            meta_dict, _ = self.parse_skill_markdown(raw_text, md_path)

            name = str(meta_dict.get("name") or "").strip()
            desc = str(meta_dict.get("description") or "").strip()
            if not name or not desc:
                raise ValueError(f"{md_path} 必须声明非空的 name 和 description")

            self._metas[name] = SkillMetadata(
                name=name,
                description=desc,
                agent_scope=tuple(meta_dict.get("agent_scope") or ()),
                required_tools=tuple(meta_dict.get("required_tools") or ()),
                tool_tags=tuple(meta_dict.get("tool_tags") or ()),
                file_path=md_path,
            )

        logger.info("SkillRegistry 初始化完成，已加载 %d 个 L1 技能摘要: %s", len(self._metas), list(self._metas))

    def list_skills_for_agent(self, agent_name: str) -> list[SkillMetadata]:
        """按子 Agent 职责域过滤可见技能（例如 data_agent 看不到退款写操作技能）。"""
        return [
            meta
            for meta in self._metas.values()
            if not meta.agent_scope or agent_name in meta.agent_scope
        ]

    def render_l1_prompt_block(self, agent_name: str) -> str:
        """🟢 生成注入子 Agent System Prompt 尾部的 L1 极简技能目录（每个技能仅 ~30 Tokens）。"""
        visible = self.list_skills_for_agent(agent_name)
        if not visible:
            return ""

        lines = [
            "\n\n=== 可按需激活的专项排障/操作技能目录 (Level-1 Index) ===",
            "当收到的任务命中以下任一专项场景时，你**必须第一时间调用 `load_skill(skill_name)`** 获取完整 SOP 步骤、表结构与专属工具，严禁跳过手册凭空猜测：",
        ]
        for m in visible:
            lines.append(f"- `{m.name}`：{m.description}")
        return "\n".join(lines)

    def get_metadata(self, skill_name: str, *, agent_name: str | None = None) -> SkillMetadata | None:
        meta = self._metas.get(skill_name)
        if meta is None:
            return None
        if agent_name and meta.agent_scope and agent_name not in meta.agent_scope:
            return None
        return meta

    def load_skill_body(self, skill_name: str, *, agent_name: str | None = None) -> str:
        """🟠 L2 按需激活：懒加载读取完整 SKILL.md SOP 正文（带进程内缓存）。"""
        meta = self.get_metadata(skill_name, agent_name=agent_name)
        if meta is None:
            allowed = [m.name for m in self.list_skills_for_agent(agent_name or "")]
            return f"[技能加载失败] 未找到或当前子 Agent 无权激活技能 '{skill_name}'。可用技能：{allowed}"

        if skill_name not in self._body_cache:
            raw_text = meta.file_path.read_text(encoding="utf-8")
            _, body = self.parse_skill_markdown(raw_text, meta.file_path)
            self._body_cache[skill_name] = body
            logger.info("按需懒加载 SKILL.md 正文入缓存 skill=%s chars=%d", skill_name, len(body))

        return self._body_cache[skill_name]