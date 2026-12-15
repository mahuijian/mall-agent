"""Token 计数器：优先 tiktoken 精确计数，失败时降级为字符估算。"""
import json
import logging
import math
from typing import Any

import tiktoken

logger = logging.getLogger(__name__)


class TokenCounter:
    PER_MESSAGE_OVERHEAD = 4   # 每条消息的角色标记开销（近似值）

    def __init__(self, model: str) -> None:
        self._encoder = self._load_encoder(model)

    @staticmethod
    def _load_encoder(model: str):
        try:
            return tiktoken.encoding_for_model(model)      # 例如 gpt-4o -> o200k_base
        except Exception:
            try:
                return tiktoken.get_encoding("o200k_base")  # 模型名不认识时的通用编码
            except Exception:
                # 离线环境下载不到词表时，只能估算。这里记录告警，服务继续运行。
                logger.warning("tiktoken 词表不可用，降级为字符估算")
                return None

    def count_text(self, text: str | None) -> int:
        if not text:
            return 0
        if self._encoder is not None:
            # disallowed_special=()：文本中出现 <|endoftext|> 等字符串时不报错
            return len(self._encoder.encode(text, disallowed_special=()))
        return self._estimate(text)

    @staticmethod
    def _estimate(text: str) -> int:
        """兜底估算：ASCII 约 4 字符 1 Token；非 ASCII（如中文）约 1 字 1 Token。宁多估，不少估。"""
        ascii_chars = sum(1 for c in text if ord(c) < 128)
        return math.ceil(ascii_chars / 4 + (len(text) - ascii_chars))

    def count_message(self, msg: dict[str, Any]) -> int:
        total = self.PER_MESSAGE_OVERHEAD + self.count_text(msg.get("content"))
        if msg.get("tool_calls"):
            total += self.count_text(json.dumps(msg["tool_calls"], ensure_ascii=False))
        return total