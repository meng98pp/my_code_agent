"""用户输入进入 Agent 循环前召回。fail-open：出错当本轮无记忆。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from my_code_agent.interfaces.events import EVENT_REMINDER, AgentEvent
from my_code_agent.interfaces.memory_types import MemoryHeader
from my_code_agent.interfaces.session_types import Session
from my_code_agent.llm.recall import MAX_RECALL
from my_code_agent.memory.index import SEARCH_K, MemoryIndex
from my_code_agent.memory.store import (
    MAX_MEMORY_BYTES,
    MAX_MEMORY_LINES,
    FileMemoryStore,
    age_days,
    age_text,
    staleness_text,
    truncate_content,
)

MIN_INPUT_CHARS = 4

SelectFn = Callable[..., Awaitable[list[str]]]


def build_reminder(header: MemoryHeader) -> str:
    content = header.path.read_text(encoding="utf-8")
    content = truncate_content(
        content,
        MAX_MEMORY_LINES,
        MAX_MEMORY_BYTES,
        f"这条记忆被截断了，用 read_file 查看完整文件：{header.path}",
    )
    days = age_days(header.mtime)
    if days <= 1:
        head = f"记忆（保存于{age_text(days)}）：{header.path}："
    else:
        head = f"{staleness_text(days)}\n\n记忆：{header.path}："
    return f"<system-reminder>\n{head}\n\n{content}\n</system-reminder>"


def _append_history(session: Session, text: str) -> None:
    try:
        from pydantic_ai.messages import ModelRequest, UserPromptPart

        session.history.append(ModelRequest(parts=[UserPromptPart(content=text)]))
    except Exception:
        session.history.append({"kind": "memory-reminder", "content": text})


async def inject_memories(
    user_input: str,
    session: Session,
    store: FileMemoryStore,
    index: MemoryIndex,
    *,
    settings: Any = None,
    sink: Any = None,
    select_fn: SelectFn | None = None,
) -> list[str]:
    """挑出未注入过的记忆，包成 system-reminder 追加到 history。返回注入的文件名。"""
    try:
        return await _inject(
            user_input,
            session,
            store,
            index,
            settings=settings,
            sink=sink,
            select_fn=select_fn,
        )
    except Exception:
        return []


async def _inject(
    user_input: str,
    session: Session,
    store: FileMemoryStore,
    index: MemoryIndex,
    *,
    settings: Any,
    sink: Any,
    select_fn: SelectFn | None,
) -> list[str]:
    if len((user_input or "").strip()) < MIN_INPUT_CHARS:
        return []
    headers = store.scan_headers()
    if not headers:
        return []
    index.ensure(headers)
    ranked = [
        name
        for name in index.search(user_input, k=SEARCH_K)
        if name not in session.surfaced_memories
    ]
    if not ranked:
        return []
    by_name = {header.filename: header for header in headers}
    candidates = [by_name[name] for name in ranked if name in by_name]
    if len(headers) < SEARCH_K:
        selected = ranked[:MAX_RECALL]
    else:
        picker = select_fn
        if picker is None:
            from my_code_agent.llm.recall import select_memories

            picker = select_memories
        try:
            selected = await picker(
                user_input,
                store.format_manifest(candidates),
                valid={item.filename for item in candidates},
                settings=settings,
            )
        except Exception:
            selected = []
        selected = [name for name in selected if name in by_name][:MAX_RECALL]
        if not selected:
            selected = ranked[:MAX_RECALL]
    injected: list[str] = []
    for filename in selected:
        if filename in session.surfaced_memories:
            continue
        header = by_name.get(filename)
        if header is None:
            continue
        try:
            text = build_reminder(header)
        except OSError:
            continue
        _append_history(session, text)
        session.surfaced_memories.add(filename)
        injected.append(filename)
        if sink is not None:
            sink.emit(
                AgentEvent(
                    kind=EVENT_REMINDER,
                    text=f"召回记忆：{filename}（{age_text(age_days(header.mtime))}）",
                )
            )
    return injected
