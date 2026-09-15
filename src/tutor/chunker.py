"""Math-aware Markdown+LaTeX chunker preserving $$...$$ blocks and theorem->proof overlap."""

import re
from typing import Dict, List

_PAGE_SPLIT_RE = re.compile(r"<!--\s*Page\s+\d+\s*-->")
_HEADING_LINE_RE = re.compile(r"^#{1,3}\s+.+$")


def _split_headings_outside_math(block: str) -> List[str]:
    """Splits a Markdown block on H1-H3 headings while ignoring `$$...$$` and code fences."""
    sections: List[str] = []
    buf: List[str] = []
    in_code = False
    in_math = False

    for line in block.splitlines():
        stripped = line.strip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            in_code = not in_code
        elif not in_code and stripped.count("$$") % 2 == 1:
            in_math = not in_math
        elif not in_code and not in_math and _HEADING_LINE_RE.match(stripped):
            if buf:
                joined = "\n".join(buf).strip()
                if joined:
                    sections.append(joined)
                buf = []
        buf.append(line)

    if buf:
        joined = "\n".join(buf).strip()
        if joined:
            sections.append(joined)
    return sections


def _split_paragraphs_math_safe(section: str, max_chunk_size: int) -> List[str]:
    """Splits oversized sections on blank lines without ever splitting inside `$$...$$`."""
    if len(section) <= max_chunk_size:
        return [section]

    # Group consecutive lines so any multi-line $$...$$ block stays atomic.
    units: List[str] = []
    cur: List[str] = []
    in_math = False
    for line in section.splitlines():
        if line.strip().count("$$") % 2 == 1:
            in_math = not in_math
        if not in_math and line.strip() == "" and cur:
            units.append("\n".join(cur).strip())
            cur = []
        else:
            cur.append(line)
    if cur:
        units.append("\n".join(cur).strip())

    out: List[str] = []
    buf = ""
    for unit in units:
        if not unit:
            continue
        candidate = f"{buf}\n\n{unit}".strip() if buf else unit
        if len(candidate) > max_chunk_size and buf:
            out.append(buf)
            buf = unit
        else:
            buf = candidate
    if buf:
        out.append(buf)
    return out


def chunk_math_markdown(
    content: str,
    course: str,
    source_name: str,
    *,
    min_chunk_size: int = 100,
    max_chunk_size: int = 2000,
    overlap_chars: int = 150,
) -> List[Dict[str, str]]:
    """Splits Markdown+LaTeX notes into chunks while preserving `$$...$$` blocks intact."""
    if not content or not content.strip():
        return []

    page_blocks = [b.strip() for b in _PAGE_SPLIT_RE.split(content) if b.strip()]
    raw_sections: List[str] = []
    for block in page_blocks:
        raw_sections.extend(_split_headings_outside_math(block))
    if not raw_sections:
        raw_sections = [content.strip()]

    sized: List[str] = []
    for sec in raw_sections:
        sized.extend(_split_paragraphs_math_safe(sec, max_chunk_size))

    merged: List[str] = []
    for sec in sized:
        if merged and len(merged[-1]) + len(sec) < min_chunk_size:
            merged[-1] = f"{merged[-1]}\n\n{sec}"
        else:
            merged.append(sec)

    chunks: List[Dict[str, str]] = []
    stem = source_name.removesuffix(".md")
    for idx, text in enumerate(merged):
        if len(text.strip()) < 30:
            continue
        chunk_text = text
        if idx > 0 and overlap_chars > 0:
            prev_tail = merged[idx - 1][-overlap_chars:]
            chunk_text = f"...{prev_tail}\n\n{text}"
        chunks.append(
            {
                "id": f"{stem}_{idx}",
                "text": chunk_text,
                "course": course,
                "source": source_name,
            }
        )
    return chunks
