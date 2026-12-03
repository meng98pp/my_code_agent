"""动态 system 段：AGENTS.md 封顶、Skill / 子 Agent 清单缓存。不依赖模型 SDK。"""

from __future__ import annotations

import os
from collections.abc import Sequence
from pathlib import Path

AGENTS_MD_MAX_BYTES = 8 * 1024


def truncate_agents_md(content: str, path: str, max_bytes: int = AGENTS_MD_MAX_BYTES) -> str:
    raw = (content or "").encode("utf-8")
    if len(raw) <= max_bytes:
        return content
    headings = [line for line in content.splitlines() if line.startswith("#")]
    if headings:
        outline = "\n".join(headings[:80])
    else:
        outline = raw[:max_bytes].decode("utf-8", errors="ignore")
    return (
        outline
        + f"\n\n（AGENTS.md 超过 {max_bytes // 1024}KB，以上是标题提纲。全文：{path}，用 read_file 读取。）"
    )


def render_agents_md(cwd: Path | None = None) -> str:
    path = (cwd or Path.cwd()) / "AGENTS.md"
    if not path.is_file():
        return ""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return ""
    body = truncate_agents_md(text, str(path))
    return "项目约定（AGENTS.md）：\n" + body


class ListingCache:
    """cwd 或目录 mtime 变了才换清单，避免每轮重扫。"""

    def __init__(self) -> None:
        self._cwd: str | None = None
        self._stamp: object = None
        self._skills = ""
        self._agents = ""

    def get(self, skill_text: str, agent_text: str, stamp: object) -> tuple[str, str]:
        cwd = os.getcwd()
        if self._cwd != cwd or self._stamp != stamp:
            self._cwd = cwd
            self._stamp = stamp
            self._skills = skill_text
            self._agents = agent_text
        return self._skills, self._agents


def listing_stamp(roots: Sequence[Path]) -> tuple:
    items: list[tuple[str, float]] = []
    for root in roots:
        try:
            mtime = root.stat().st_mtime if root.exists() else 0.0
        except OSError:
            mtime = 0.0
        items.append((str(root), mtime))
    return tuple(items)
