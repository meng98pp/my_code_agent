"""按项目隔离的 Markdown 记忆。路径来自配置的记忆根，不写 Path.home()。"""

from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path

from my_code_agent.interfaces.memory_types import MemoryHeader
from my_code_agent.safety.path_policy import is_memory_path

INDEX_NAME = "MEMORY.md"
MAX_INDEX_LINES = 200
MAX_INDEX_BYTES = 25_000
MAX_MEMORY_LINES = 200
MAX_MEMORY_BYTES = 4096
FRONTMATTER_MAX_LINES = 30


def truncate_content(content: str, max_lines: int, max_bytes: int, notice: str) -> str:
    """先行数、再字节；截断后附提示。"""
    lines = content.splitlines()
    truncated = False
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        truncated = True
    text = "\n".join(lines)
    encoded = text.encode("utf-8")
    if len(encoded) > max_bytes:
        text = encoded[:max_bytes].decode("utf-8", errors="ignore")
        if "\n" in text:
            text = text[: text.rfind("\n")]
        truncated = True
    if truncated:
        text += f"\n\n> {notice}"
    return text


def parse_frontmatter(path: Path) -> dict[str, str]:
    try:
        with open(path, encoding="utf-8") as fh:
            lines = [fh.readline() for _ in range(FRONTMATTER_MAX_LINES)]
    except OSError:
        return {}
    if not lines or lines[0].strip() != "---":
        return {}
    fields: dict[str, str] = {}
    for line in lines[1:]:
        if line.strip() == "---":
            break
        key, sep, value = line.partition(":")
        if sep:
            fields[key.strip()] = value.strip().strip('"').strip("'")
    return fields


def age_days(mtime: float) -> int:
    return max(0, int((time.time() - mtime) // 86400))


def age_text(days: int) -> str:
    if days == 0:
        return "今天"
    if days == 1:
        return "昨天"
    return f"{days} 天前"


def staleness_text(days: int) -> str:
    return (
        f"这条记忆已保存 {days} 天。它是写入当时的快照，不是当前仓库状态——"
        "路径、函数名可能已过期，先核对代码再当事实用。"
    )


class FileMemoryStore:
    """当前 cwd 对应的记忆目录。"""

    def __init__(self, root: Path) -> None:
        self._root = Path(root)

    def memory_dir(self) -> Path:
        try:
            return self._root.expanduser().resolve()
        except (OSError, RuntimeError):
            return self._root.expanduser()

    def index_path(self) -> Path:
        return self.memory_dir() / INDEX_NAME

    def ensure_memory_dir(self) -> None:
        self.memory_dir().mkdir(parents=True, exist_ok=True)

    def scan_headers(self) -> list[MemoryHeader]:
        directory = self.memory_dir()
        if not directory.is_dir():
            return []
        headers: list[MemoryHeader] = []
        for path in directory.glob("*.md"):
            if path.name == INDEX_NAME:
                continue
            try:
                if path.stat().st_size == 0:
                    continue
            except OSError:
                continue
            fields = parse_frontmatter(path)
            headers.append(
                MemoryHeader(
                    filename=path.name,
                    path=path,
                    mtime=path.stat().st_mtime,
                    name=fields.get("name", path.stem),
                    description=fields.get("description", ""),
                    type=fields.get("type", ""),
                )
            )
        headers.sort(key=lambda item: item.mtime, reverse=True)
        return headers

    def format_manifest(self, headers: list[MemoryHeader] | None = None) -> str:
        items = headers if headers is not None else self.scan_headers()
        lines = []
        for header in items:
            day = datetime.fromtimestamp(header.mtime).strftime("%Y-%m-%d")
            lines.append(f"- [{header.type}] {header.filename}（{day}）：{header.description}")
        return "\n".join(lines)

    def format_listing(self) -> str:
        directory = self.memory_dir()
        headers = self.scan_headers()
        lines = [f"记忆目录：{directory}"]
        if not headers:
            lines.append("（还没有任何记忆）")
            return "\n".join(lines)
        for header in headers:
            lines.append(
                f"  [{header.type or '?'}] {header.filename}（{age_text(age_days(header.mtime))}）"
            )
            if header.description:
                lines.append(f"      {header.description}")
        return "\n".join(lines)

    def read_index(self) -> str | None:
        path = self.index_path()
        if not path.is_file():
            return None
        try:
            content = path.read_text(encoding="utf-8")
        except OSError:
            return None
        if not content.strip():
            return None
        return truncate_content(
            content,
            MAX_INDEX_LINES,
            MAX_INDEX_BYTES,
            "警告：MEMORY.md 超过上限（200 行 / 25KB），只加载了一部分。索引保持每条一行。",
        )

    def contains(self, path: str) -> bool:
        return is_memory_path(path, self.memory_dir())


def has_memory_writes(messages: list, memory_root: Path) -> bool:
    """本轮是否已有写向记忆根的 write_file / edit_file。"""
    for message in messages or ():
        for part in getattr(message, "parts", ()) or ():
            if getattr(part, "part_kind", "") != "tool-call":
                continue
            if getattr(part, "tool_name", "") not in ("write_file", "edit_file"):
                continue
            raw = part.args_as_dict() if hasattr(part, "args_as_dict") else getattr(part, "args", {})
            path = ""
            if isinstance(raw, dict):
                path = str(raw.get("path", ""))
            if is_memory_path(path, memory_root):
                return True
    return False
