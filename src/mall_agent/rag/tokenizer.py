"""电商 RAG 专用分词器：专有符号正则保护 + jieba 搜索引擎分词 + 客服停用词过滤。"""
import re
import jieba

# 1. 注册电商领域专有词汇，防止 jieba 拆散
for _word in ("极光手表", "运费险", "价保", "定金膨胀", "七天无理由", "原路退回", "风控拦截"):
    jieba.add_word(_word, freq=10000)

# 2. 客服高频无意义口语停用词（生产环境可外置为 stopwords.txt）
STOPWORDS: frozenset[str] = frozenset({
    "的", "了", "吗", "呢", "啊", "吧", "呀", "是", "在", "有", "和", "与", "或",
    "怎么", "怎么办", "如何", "为什么", "请问", "一下", "什么", "意思", "提示",
    "显示", "出现", "报错", "问题", "你好", "客服", "帮我", "看看", "这个", "那个",
})

# 3. 专有 Token 正则（按优先级从高到低排列）
_SPECIAL_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    # 类名#方法名 或 类名.方法名，如 RefundClient#applyRefund
    ("symbol", re.compile(r"\b[A-Za-z_][A-Za-z0-9_]*[#.][A-Za-z_][A-Za-z0-9_]*\b")),
    # SKU 编码，如 SKU-W3PM-49-TI（至少两段连字符）
    ("sku", re.compile(r"\b[A-Za-z0-9]+(?:-[A-Za-z0-9]+){2,}\b")),
    # 错误码，如 ERR_4002, PAY_ERR_105
    ("err", re.compile(r"\b[A-Za-z]{2,}(?:_[A-Za-z0-9]+)+\b")),
    # 版本号，如 v2.3.1 或 2.3.1
    ("ver", re.compile(r"\bv?\d+\.\d+(?:\.\d+)?\b", re.IGNORECASE)),
]

_PURE_PUNCT_RE = re.compile(r"^[\W_]+$", re.UNICODE)


def tokenize(text: str) -> list[str]:
    """
    入库与查询必须共用此函数！
    任何分词逻辑修改都必须升级 PIPELINE_VERSION 并重刷索引。
    """
    if not text:
        return []

    tokens: list[str] = []
    remaining = text

    # 第一步：提取并保护专有符号，用空格替换原位置防止粘连
    for kind, pattern in _SPECIAL_PATTERNS:
        matches = list(pattern.finditer(remaining))
        if not matches:
            continue
        for m in matches:
            raw = m.group(0).lower()
            if kind == "ver":
                # v2.3.1 -> 2.3.1 统一格式
                tokens.append(raw.lstrip("v"))
            elif kind == "symbol":
                tokens.append(raw)
                # 同时产出类名与方法名子词
                for part in re.split(r"[#.]", raw):
                    if len(part) > 1:
                        tokens.append(part)
            elif kind == "err":
                tokens.append(raw)
                # ERR_4002 额外提取尾部纯数字码 4002，支持用户只搜 "4002"
                parts = raw.split("_")
                if parts[-1].isdigit() and len(parts[-1]) >= 3:
                    tokens.append(parts[-1])
            else:
                tokens.append(raw)
        remaining = pattern.sub(" ", remaining)

    # 第二步：剩余文本转小写，用 jieba 搜索引擎模式切分中文与普通英文型号（如 w3, pro, esim）
    for word in jieba.cut_for_search(remaining.lower()):
        w = word.strip()
        if not w or w in STOPWORDS or _PURE_PUNCT_RE.match(w):
            continue
        tokens.append(w)

    return tokens