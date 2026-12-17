"""纯函数：Markdown 解析与切分（不依赖 Qdrant/模型，便于单元测试）。"""
import re
from dataclasses import dataclass

HEADING_RE = re.compile(r"^(#{1,6})\s+(.*\S)\s*$")
FENCE_RE = re.compile(r"^\s*(```|~~~)")

PARENT_MAX = 3000     # 父块上限：约等于一个完整小节，命中后整块给 LLM
CHILD_MAX = 600       # 子块上限：用于 embedding 与精准检索（中文约 300~400 token）
CHILD_OVERLAP = 100   # 相邻子块的重叠（以整块为单位保留）


@dataclass
class Section:
    path: list[str]   # 标题面包屑，如 ["Spring Boot", "配置", "日志"]
    body: str         # 小节正文（含标题行）


@dataclass
class Chunk:
    chunk_index: int   # 文档内全局序号（用于幂等覆盖）
    parent_index: int  # 所属父块序号
    section: str       # 面包屑字符串
    text: str          # 子块文本（带面包屑前缀，用于 embedding）
    parent_text: str   # 父块完整文本（检索命中后返回给 LLM）


def split_sections(md: str, doc_title: str) -> list[Section]:
    """按标题切出小节；代码块内的 `# xxx` 不当作标题。"""
    sections: list[Section] = []
    stack: list[tuple[int, str]] = []  # 标题栈 [(level, title)]
    buf: list[str] = []
    in_fence = False

    def flush():
        nonblank = [l for l in buf if l.strip()]
        # 只有标题没有正文的节直接跳过，其内容会落在子节里
        if nonblank and not (len(nonblank) == 1 and HEADING_RE.match(nonblank[0])):
            path = [t for _, t in stack] or [doc_title]
            sections.append(Section(path=path, body="\n".join(buf).strip()))
        buf.clear()

    for line in md.splitlines():
        is_fence = bool(FENCE_RE.match(line))
        if is_fence:
            in_fence = not in_fence
        m = None if (in_fence or is_fence) else HEADING_RE.match(line)
        if m:
            flush()  # 注意：先 flush 再修改栈，旧内容归属旧标题路径
            lvl = len(m.group(1))
            while stack and stack[-1][0] >= lvl:
                stack.pop()
            stack.append((lvl, m.group(2).strip()))
        buf.append(line)
    flush()
    return sections


def to_blocks(text: str) -> list[str]:
    """把正文切成「不可再分」的块：代码块、表格整体保留；段落按空行分隔。"""
    blocks: list[str] = []
    cur: list[str] = []
    in_fence = False
    prev_table = False

    def emit():
        if cur:
            blocks.append("\n".join(cur).strip("\n"))
            cur.clear()

    for line in text.splitlines():
        s = line.strip()
        if FENCE_RE.match(line):
            if not in_fence:
                emit()
            in_fence = not in_fence
            cur.append(line)
            if not in_fence:
                emit()
            continue
        if in_fence:
            cur.append(line)
            continue
        if not s:
            emit()
            continue
        is_table = s.startswith("|")
        if is_table != prev_table:
            emit()
        cur.append(line)
        prev_table = is_table
    emit()
    return [b for b in blocks if b.strip()]


def _pack_lines(lines: list[str], max_chars: int) -> list[str]:
    out, cur, n = [], [], 0
    for ln in lines:
        add = len(ln) + 1
        if cur and n + add > max_chars:
            out.append("\n".join(cur))
            cur, n = [], 0
        cur.append(ln)
        n += add
    if cur:
        out.append("\n".join(cur))
    return out


def split_oversize(block: str, max_chars: int) -> list[str]:
    """超长块的兜底切分：超长表格每段都重复表头；超长代码块每段都重新包围栏。"""
    lines = block.split("\n")
    head = lines[0].strip()
    if FENCE_RE.match(head):
        fence = head[:3]
        has_close = len(lines) > 1 and lines[-1].strip().startswith(fence)
        body = lines[1:-1] if has_close else lines[1:]
        room = max_chars - len(head) - 8
        return [f"{head}\n{p}\n{fence}" for p in _pack_lines(body, room)]
    if head.startswith("|") and len(lines) > 2:
        header = lines[:2]
        room = max_chars - sum(len(l) + 1 for l in header)
        return ["\n".join(header + [p]) for p in _pack_lines(lines[2:], room)]
    return _pack_lines(lines, max_chars)


def pack_blocks(blocks: list[str], max_chars: int, overlap: int) -> list[str]:
    """把块贪心地打包成不超过 max_chars 的片段，相邻片段保留 overlap 长度的尾部块。"""
    pieces: list[str] = []
    for b in blocks:
        pieces.extend(split_oversize(b, max_chars) if len(b) > max_chars else [b])

    def size(xs: list[str]) -> int:
        return sum(len(x) for x in xs) + 2 * max(len(xs) - 1, 0)

    out: list[str] = []
    cur: list[str] = []
    for p in pieces:
        if cur and size(cur + [p]) > max_chars:
            out.append("\n\n".join(cur))
            tail: list[str] = []
            for x in reversed(cur):          # 从尾部取整块作为重叠
                if size([x] + tail) > overlap:
                    break
                tail.insert(0, x)
            while tail and size(tail + [p]) > max_chars:
                tail.pop(0)
            cur = tail
        cur.append(p)
    if cur:
        out.append("\n\n".join(cur))
    return out


def build_chunks(md: str, doc_title: str) -> list[Chunk]:
    """父子两层切分：小节 -> 父块 -> 子块。"""
    chunks: list[Chunk] = []
    parent_idx = 0
    for sec in split_sections(md, doc_title):
        crumb = " > ".join(sec.path)
        for parent_text in pack_blocks(to_blocks(sec.body), PARENT_MAX, 0):
            for child in pack_blocks(to_blocks(parent_text), CHILD_MAX, CHILD_OVERLAP):
                chunks.append(Chunk(
                    chunk_index=len(chunks),
                    parent_index=parent_idx,
                    section=crumb,
                    text=f"[{crumb}]\n{child}",  # 面包屑拼进向量输入，提升语义定位
                    parent_text=parent_text,
                ))
            parent_idx += 1
    return chunks