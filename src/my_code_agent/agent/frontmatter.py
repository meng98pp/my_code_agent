"""最简 YAML 头解析。只认 name / description / tools 这类一行一项。"""

from __future__ import annotations

from pathlib import Path


def parse_frontmatter(path: Path) -> tuple[dict[str, str], str]:
    """返回 (字段, 正文)。无 --- 头则字段为空、正文为全文。"""
    text = path.read_text(encoding="utf-8")
    if not text.startswith("---"):
        return {}, text.strip()
    pieces = text.split("---", 2)
    if len(pieces) < 3:
        return {}, text.strip()
    fields: dict[str, str] = {}
    for line in pieces[1].splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or ":" not in stripped:
            continue
        key, value = stripped.split(":", 1)
        fields[key.strip()] = value.strip().strip('"').strip("'")
    return fields, pieces[2].strip()
