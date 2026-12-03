"""后台记忆 fork：装配文件三件套 + 写闸。不 import ui。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from pydantic_ai import Agent, Tool
from pydantic_ai.capabilities import Hooks
from pydantic_ai.usage import UsageLimits

from my_code_agent.agent.instructions import INSTRUCTIONS
from my_code_agent.interfaces.events import EVENT_REMINDER, AgentEvent
from my_code_agent.interfaces.tools import AgentDeps
from my_code_agent.llm import build_chat_model, build_model_settings
from my_code_agent.memory.instructions import render_memory_instructions
from my_code_agent.memory.policy import (
    MAX_FORK_REQUESTS,
    dream_due,
    dream_prompt,
    extract_prompt,
    lock_path,
)
from my_code_agent.memory.store import FileMemoryStore, has_memory_writes
from my_code_agent.tool.file import edit_file, read_file, write_file
from my_code_agent.tool.file_state import ReadFileState


def memory_fork_hooks(memory_root: Path) -> Hooks:
    hooks = Hooks()

    @hooks.on.tool_execute
    async def _gate(ctx, *, call, tool_def, args, handler):
        from my_code_agent.memory.policy import apply_fork_tool

        mapped = dict(args) if isinstance(args, dict) else {}
        if not mapped:
            dump = getattr(args, "model_dump", None)
            if callable(dump):
                mapped = dict(dump())
        return await apply_fork_tool(call.tool_name, mapped, handler, memory_root)

    return hooks


class MemoryBackground:
    def __init__(
        self,
        *,
        settings: Any,
        store: FileMemoryStore,
        sink: Any,
        project_dir: Path,
    ) -> None:
        self._settings = settings
        self._store = store
        self._sink = sink
        self._project_dir = Path(project_dir)
        self._tasks: set[asyncio.Task] = set()
        self._agent: Agent | None = None

    def _fork_agent(self) -> Agent:
        if self._agent is None:
            root = self._store.memory_dir()
            self._agent = Agent(
                build_chat_model(self._settings),
                instructions=[INSTRUCTIONS, render_memory_instructions(self._store)],
                model_settings=build_model_settings(self._settings),
                tools=[
                    read_file,
                    Tool(edit_file, sequential=True, name="edit_file"),
                    Tool(write_file, sequential=True, name="write_file"),
                ],
                deps_type=AgentDeps,
                capabilities=[memory_fork_hooks(root)],
            )
        return self._agent

    def schedule(self, history: list, new_messages: list, session_id: str) -> None:
        if any(not task.done() for task in self._tasks):
            return
        task = asyncio.create_task(self._run(list(history), list(new_messages), session_id))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def drain(self, timeout: float = 60) -> None:
        pending = [task for task in self._tasks if not task.done()]
        if not pending:
            return
        await asyncio.wait(pending, timeout=timeout)

    async def dream(self, history: list, *, force: bool = False, session_id: str = "") -> str:
        if not force and not dream_due(self._store.memory_dir(), self._project_dir, session_id):
            return ""
        headers = self._store.scan_headers()
        if not headers:
            return "还没有任何记忆，无需整理"
        try:
            result = await self._fork_agent().run(
                dream_prompt(self._store.memory_dir(), self._store.format_manifest(headers)),
                message_history=history,
                deps=AgentDeps(session_id=session_id or "memory", read_file_state=ReadFileState()),
                usage_limits=UsageLimits(request_limit=MAX_FORK_REQUESTS),
            )
            lock_path(self._store.memory_dir()).touch()
            return str(getattr(result, "output", "") or "已整理记忆")
        except Exception as exc:
            return f"整理记忆出错：{type(exc).__name__}: {exc}"

    async def _run(self, history: list, new_messages: list, session_id: str) -> None:
        try:
            if not has_memory_writes(new_messages, self._store.memory_dir()):
                await self._extract(history, session_id)
            note = await self.dream(history, session_id=session_id)
            if note and "无需整理" not in note and "出错" not in note:
                self._emit(note)
        except Exception as exc:
            self._emit(f"后台记忆任务出错：{type(exc).__name__}: {exc}")

    async def _extract(self, history: list, session_id: str) -> None:
        manifest = self._store.format_manifest()
        result = await self._fork_agent().run(
            extract_prompt(manifest),
            message_history=history,
            deps=AgentDeps(session_id=session_id, read_file_state=ReadFileState()),
            usage_limits=UsageLimits(request_limit=MAX_FORK_REQUESTS),
        )
        written = _written_names(result.new_messages(), self._store.memory_dir())
        if written:
            self._emit("后台提炼保存了记忆：" + "、".join(written))

    def _emit(self, text: str) -> None:
        if self._sink is None or not text:
            return
        self._sink.emit(AgentEvent(kind=EVENT_REMINDER, text=text))


def _written_names(messages: list, memory_root: Path) -> list[str]:
    from my_code_agent.safety.path_policy import is_memory_path

    names: list[str] = []
    for message in messages or ():
        for part in getattr(message, "parts", ()) or ():
            if getattr(part, "part_kind", "") != "tool-call":
                continue
            if getattr(part, "tool_name", "") not in ("write_file", "edit_file"):
                continue
            raw = part.args_as_dict() if hasattr(part, "args_as_dict") else getattr(part, "args", {})
            path = str(raw.get("path", "")) if isinstance(raw, dict) else ""
            if is_memory_path(path, memory_root):
                name = Path(path).name
                if name != "MEMORY.md" and name not in names:
                    names.append(name)
    return names
