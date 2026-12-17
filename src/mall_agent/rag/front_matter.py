import re

_FM_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*\n", re.DOTALL)


def parse_front_matter(markdown_text: str) -> tuple[dict[str, str], str]:
    """
    解析 Markdown 顶部的简易 YAML Front Matter。
    返回: (metadata字典, 去除Front Matter后的正文)
    """
    match = _FM_RE.match(markdown_text)
    if not match:
        return {}, markdown_text

    meta: dict[str, str] = {}
    for raw_line in match.group(1).splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or ":" not in line:
            continue
        key, val = line.split(":", 1)
        meta[key.strip()] = val.strip().strip("\"'")

    body = markdown_text[match.end():]
    return meta, body