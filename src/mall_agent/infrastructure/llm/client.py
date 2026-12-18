"""LLM 客户端（基础设施层）。统一封装 OpenAI 兼容协议调用，并解析用量与缓存字段。"""
import logging
import time
from dataclasses import dataclass
from typing import Any

from openai import APIError, AsyncOpenAI

from mall_agent.core.config import LLMSettings, get_settings
from mall_agent.core.exceptions import AppError, ErrorCode

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class UsageStats:
    """单次调用的用量。"""
    prompt_tokens: int = 0
    cached_tokens: int = 0          # 命中缓存的输入 Token
    cache_write_tokens: int = 0     # 写入缓存的 Token
    completion_tokens: int = 0


@dataclass(frozen=True)
class LLMResult:
    """LLM 返回结果。message 已转为 OpenAI 格式 dict，可直接放入 messages。"""
    message: dict[str, Any]
    model: str
    usage: UsageStats
    latency_ms: int


def _read_int(obj: Any, field: str) -> int:
    if obj is None:
        return 0
    return int(getattr(obj, field, None) or 0)


def parse_usage(usage: Any) -> UsageStats:
    """从 usage 中读取缓存字段。
    OpenAI Chat Completions：usage.prompt_tokens_details.cached_tokens / cache_write_tokens
    部分兼容厂商使用非标准字段，放在 model_extra 中，这里做兜底读取。"""
    if usage is None:
        return UsageStats()
    details = getattr(usage, "prompt_tokens_details", None)
    cached = _read_int(details, "cached_tokens")
    if cached == 0:
        extra = getattr(usage, "model_extra", None) or {}
        cached = int(extra.get("prompt_cache_hit_tokens") or 0)
    return UsageStats(
        prompt_tokens=_read_int(usage, "prompt_tokens"),
        cached_tokens=cached,
        cache_write_tokens=_read_int(details, "cache_write_tokens"),
        completion_tokens=_read_int(usage, "completion_tokens"),
    )


class LLMClient:
    def __init__(self, settings: LLMSettings | None = None) -> None:
        s = settings or get_settings().llm
        self._settings = s
        self._client = AsyncOpenAI(
            api_key=s.api_key.get_secret_value(),
            base_url=s.base_url or None,
            timeout=s.timeout_seconds,
            max_retries=s.max_retries,
        )

    async def chat(self, *, model: str, messages: list[dict[str, Any]],
                   tools: list[dict[str, Any]] | None = None,
                   temperature: float = 0.2) -> LLMResult:
        kwargs: dict[str, Any] = {"model": model, "messages": messages, "temperature": temperature}
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"
        if self._settings.prompt_cache_key:
            # 非标准参数走 extra_body，不依赖 SDK 版本是否已内置该参数
            kwargs["extra_body"] = {"prompt_cache_key": self._settings.prompt_cache_key}

        start = time.perf_counter()
        try:
            resp = await self._client.chat.completions.create(**kwargs)
        except APIError as exc:
            logger.exception("LLM 调用失败 model=%s", model)
            raise AppError(ErrorCode.LLM_UNAVAILABLE, "智能客服繁忙，请稍后重试",
                           http_status=503) from exc
        latency_ms = int((time.perf_counter() - start) * 1000)

        return LLMResult(
            message=resp.choices[0].message.model_dump(exclude_none=True),
            model=resp.model,
            usage=parse_usage(resp.usage),
            latency_ms=latency_ms,
        )

    async def chat_query_rewrite(self, model: str,
                   messages: list[dict[str, Any]],
                   temperature: float = 0.2) -> str:
        kwargs: dict[str, Any] = {"model": model, "messages": messages, "temperature": temperature}

        start = time.perf_counter()
        try:
            resp = await self._client.chat.completions.create(**kwargs)
        except APIError as exc:
            logger.exception("LLM 调用失败 model=%s", model)
            raise AppError(ErrorCode.LLM_UNAVAILABLE, "智能客服繁忙，请稍后重试",
                           http_status=503) from exc
        latency_ms = int((time.perf_counter() - start) * 1000)
        logger.info("chat_query_rewrite response=%s, 耗时=%s", resp.choices[0].message, latency_ms)
        return resp.choices[0].message.content or ''.strip().strip("\"'")


    async def chat_stream(self, model: str, messages: list[dict[str, Any]],
                          temperature=0.1):
        stream = await self._client.chat.completions.create(
            model= model,
            messages=messages,
            stream=True,
            stream_options={
                "include_usage": True
            },
            temperature= temperature
        )

        return stream