"""受控后台异步记忆提取池（对标 Spring ThreadPoolTaskExecutor）。"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from mall_agent.memory.long_term.manager import LongTermMemoryManager

logger = logging.getLogger(__name__)


class BackgroundMemoryWorker:
    """后台异步记忆提取器：
    1. 强引用集合 `_tasks` 防止 Python GC 中途销毁未完成协程；
    2. `asyncio.Semaphore` 控制最大并发提取数，防止大促流量突发打爆 LLM 配额与 PG 连接池；
    3. `aclose()` 支持 FastAPI lifespan 优雅停机（等待在途提取落库完成再关闭连接）。
    """

    def __init__(self, manager: LongTermMemoryManager, *, max_concurrency: int = 4) -> None:
        self._manager = manager
        self._sem = asyncio.Semaphore(max_concurrency)
        self._tasks: set[asyncio.Task[Any]] = set()
        self._closed = False

    def submit(
        self,
        *,
        tenant_id: str,
        user_id: str,
        thread_id: str,
        turn_transcript: str,
        order_no: str | None = None,
    ) -> bool:
        """非阻塞投递（耗时 < 0.05ms），立即返回，绝不拖慢主请求 SSE 关闭。"""
        if self._closed:
            logger.warning("BackgroundMemoryWorker 已关闭，忽略新提取任务 thread_id=%s", thread_id)
            return False

        task = asyncio.create_task(
            self._run_guarded(
                tenant_id=tenant_id,
                user_id=user_id,
                thread_id=thread_id,
                turn_transcript=turn_transcript,
                order_no=order_no,
            ),
            name=f"ltm-extract-{thread_id}",
        )
        # ★ 强引用持有 + 完成自动摘除，彻底杜绝 GC 静默丢任务
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return True

    async def _run_guarded(self, **kwargs: Any) -> None:
        async with self._sem:
            try:
                stats = await self._manager.consolidate_from_turn(**kwargs)
                logger.info(
                    "后台长期记忆提炼完成 thread_id=%s stats=%s",
                    kwargs.get("thread_id"), stats,
                )
            except Exception:  # noqa: BLE001
                # 旁路异常隔离：记忆提取失败只打告警日志，绝不影响任何在线会话
                logger.exception("后台长期记忆提炼异常 thread_id=%s", kwargs.get("thread_id"))

    async def flush_all(self, timeout: float = 15.0) -> None:
        """测试验证或应用停机时调用：等待当前所有在途异步提取任务落库完毕。"""
        if not self._tasks:
            return
        pending = list(self._tasks)
        logger.info("等待 %d 个后台长期记忆任务排空...", len(pending))
        await asyncio.wait(pending, timeout=timeout)

    async def aclose(self, timeout: float = 15.0) -> None:
        """对应 Spring setWaitForTasksToCompleteOnShutdown(true)。"""
        self._closed = True
        await self.flush_all(timeout=timeout)