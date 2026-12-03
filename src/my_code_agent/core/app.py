"""一轮输入的编排：压缩水位 → 检查点 → 召回 → 模型循环 → jsonl。"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Literal

from my_code_agent.agent import AgentCatalog, PydanticAgentRunner, build_agent
from my_code_agent.agent.api_log import format_api_detail
from my_code_agent.config import AppPaths, Settings
from my_code_agent.core.compact import (
    auto_compact_if_needed,
    compact_threshold,
    context_tokens,
    run_compact,
)
from my_code_agent.interfaces.ask import AskUserPort, PlanApprovalPort
from my_code_agent.interfaces.events import EventSink
from my_code_agent.interfaces.permissions import MODES, ApprovalPort
from my_code_agent.interfaces.session_types import Session
from my_code_agent.interfaces.tasking import DispatchLedger
from my_code_agent.interfaces.tools import AgentDeps
from my_code_agent.llm.classifier import classify
from my_code_agent.memory.index import MemoryIndex
from my_code_agent.memory.instructions import render_memory_instructions
from my_code_agent.memory.policy import touch_session_marker
from my_code_agent.memory.recall import inject_memories
from my_code_agent.memory.store import FileMemoryStore
from my_code_agent.safety.audit import format_recent, read_recent
from my_code_agent.safety.path_policy import writable_roots
from my_code_agent.safety.permissions import MODE_LABELS, PermissionState
from my_code_agent.session import CallTrace, FileHistory, SessionStore, TasksStore
from my_code_agent.tool import ReadFileState, bootstrap_tools
from my_code_agent.tool.mcp import McpRegistry
from my_code_agent.tool.skills import SkillCatalog

from .approvals import ApprovalQueue
from .jobs import JobRegistry
from .memory_bg import MemoryBackground

TurnAction = Literal["ok", "exit", "continue"]

HELP_TEXT = """可用命令（L5）：
  /help         显示本说明
  /exit         退出
  /status       会话、模型、token、上下文水位
  /new          新会话（保留权限模式与 MCP 连接）
  /resume       从本项目 jsonl 恢复会话
  /rewind       回退对话和/或跟踪过的文件
  /undo         撤销最近一次 write_file / edit_file
  /compact      压缩上下文，可带补充说明
  /audit        最近工具审计
  /api-detail   本轮模型请求次数与 finish_reason
  /jobs         列出后台 job
  /mode         循环切换权限；也可 /mode default|acceptEdits|plan|auto|bypass
  /agents       列出可派出的子 Agent 类型
  /mcp          查看 MCP server 状态与工具名
  /memory       列出记忆条目
  /dream        立即整理记忆
会话、审计、调用链落在 CODE_AGENT_HOME 下按工作目录隔离；MEMORY.md 不会整份注入 system。
调用链：traces/<session_id>.jsonl（模型请求/响应、工具调用/结果，一步一行）。
"""


class App:
    """会话级编排：斜杠命令在这里处理，自然语言交给 runner（框架再调工具/hook）。"""

    def __init__(
        self,
        settings: Settings,
        paths: AppPaths,
        sink: EventSink,
        approval: ApprovalPort | None = None,
        ask_user: AskUserPort | None = None,
        plan_approval: PlanApprovalPort | None = None,
    ) -> None:
        self.settings = settings
        self.paths = paths
        self.sink = sink
        self._permission_state = PermissionState()
        self._approval = approval
        self._ask_user = ask_user
        self._plan_approval = plan_approval
        self._dispatch_ledger = DispatchLedger()
        self._approval_queue = ApprovalQueue()
        self._catalog = AgentCatalog(settings)
        self._skill_catalog = SkillCatalog(
            user_root=paths.skills_dir(),
            project_root=Path.cwd() / ".my-code-agent" / "skills",
        )
        self._mcp_registry = McpRegistry(
            user_config=paths.mcp_config(),
            project_config=Path.cwd() / ".mcp.json",
            log_dir=paths.mcp_logs_dir(),
        )
        self._memory_store = FileMemoryStore(paths.memory_dir())
        self._memory_store.ensure_memory_dir()
        self._memory_index = MemoryIndex()
        self._memory_bg = MemoryBackground(
            settings=settings,
            store=self._memory_store,
            sink=sink,
            project_dir=paths.project_dir(),
        )
        self._store = SessionStore(paths.project_dir())
        self._trace = CallTrace(paths.project_dir(), session_id="")
        self._api_calls: list = []
        listing_roots = [
            paths.skills_dir(),
            Path.cwd() / ".my-code-agent" / "skills",
            Path.cwd() / ".my-code-agent" / "agents",
        ]
        registry = bootstrap_tools()
        self._self_checks = registry.self_checks()
        self._runner = PydanticAgentRunner(
            build_agent(
                settings,
                tools=registry.as_pydantic_tools(),
                agent_listing=self._catalog.format_listing,
                skill_listing=self._skill_catalog.format_listing,
                memory_instructions=lambda: render_memory_instructions(self._memory_store),
                listing_roots=listing_roots,
            ),
            sink=sink,
        )
        self._bind_session(str(uuid.uuid4()))

    def _bind_session(self, session_id: str) -> None:
        """换会话：清 history / 白名单 / 已读 / jobs / tasks / 检查点；模式与 MCP 不动。"""
        old_jobs = getattr(self, "_job_registry", None)
        if old_jobs is not None:
            old_jobs.shutdown()
        self.session = Session(session_id=session_id, model_name=self.settings.model)
        self._read_file_state = ReadFileState()
        self._file_history = FileHistory(session_id, root=self.paths.project_dir())
        self._job_registry = JobRegistry(session_id, root=self.paths.home)
        self._tasks_store = TasksStore(session_id, root=self.paths.tasks_dir(session_id))
        self.paths.plans_dir().mkdir(parents=True, exist_ok=True)
        self._api_calls = []
        self._trace.rebind(session_id)
        self._permission_state.clear_session_allowed()
        touch_session_marker(self.paths.project_dir(), session_id)

    async def handle_line(self, raw: str) -> TurnAction:
        """空行忽略；/ 开头走命令；其余：自动压缩 → 检查点 → 召回 → 模型。"""
        text = raw.strip()
        if not text:
            return "continue"
        if text.startswith("/"):
            return await self._dispatch_command(text)
        new_state = await auto_compact_if_needed(
            session=self.session,
            settings=self.settings,
            store=self._store,
            read_file_state=self._read_file_state,
            file_history=self._file_history,
            sink=self.sink,
        )
        if new_state is not None:
            self._read_file_state = new_state
        self._file_history.make_checkpoint(len(self.session.history), text)
        ctx = self._make_deps()
        before = len(self.session.history)
        store = getattr(self, "_memory_store", None)
        index = getattr(self, "_memory_index", None)
        if store is not None and index is not None:
            await inject_memories(
                text,
                self.session,
                store,
                index,
                settings=self.settings,
                sink=self.sink,
            )
        injected = self.session.history[before:]
        if injected:
            self._store.append(self.session.session_id, injected)
        result = await self._runner.run_turn(text, self.session, ctx)
        self._store.append(self.session.session_id, result.new_messages)
        self.session.last_api_calls = list(self._api_calls)
        bg = getattr(self, "_memory_bg", None)
        if bg is not None:
            bg.schedule(self.session.history, result.new_messages, self.session.session_id)
        await self.flush_sub_approvals()
        return "ok"

    def _make_deps(self) -> AgentDeps:
        return AgentDeps(
            session_id=self.session.session_id,
            read_file_state=self._read_file_state,
            file_history=self._file_history,
            job_registry=self._job_registry,
            permission_state=self._permission_state,
            approval=self._approval,
            writable_roots=writable_roots(
                workspace=Path.cwd(),
                data_home=self.paths.home,
                memory_root=self.paths.memory_dir(),
            ),
            memory_root=self.paths.memory_dir(),
            self_checks=self._self_checks,
            settings=self.settings,
            sink=self.sink,
            classifier=classify,
            tasks_store=self._tasks_store,
            plan_file=self.paths.plan_file(self.session.session_id),
            ask_user=self._ask_user,
            plan_approval=self._plan_approval,
            dispatch_ledger=self._dispatch_ledger,
            approval_queue=self._approval_queue,
            catalog=self._catalog,
            skill_catalog=getattr(self, "_skill_catalog", None),
            mcp_toolsets=(
                self._mcp_registry.active_toolsets()
                if getattr(self, "_mcp_registry", None) is not None
                else None
            ),
            api_calls=self._api_calls,
            audit_root=self.paths.project_dir(),
            trace=self._trace,
        )

    def task_panel_text(self) -> str:
        store = getattr(self, "_tasks_store", None)
        if store is None:
            return ""
        return store.format_panel()

    async def start_mcp(self) -> str:
        registry = getattr(self, "_mcp_registry", None)
        if registry is None:
            return ""
        try:
            return await registry.startup()
        except Exception as exc:
            return f"MCP 启动出错（已忽略）：{type(exc).__name__}: {exc}"

    async def shutdown_mcp(self) -> None:
        registry = getattr(self, "_mcp_registry", None)
        if registry is not None:
            await registry.shutdown()

    def close(self) -> None:
        registry = getattr(self, "_job_registry", None)
        if registry is not None:
            registry.shutdown()

    async def _dispatch_command(self, text: str) -> TurnAction:
        name, _, args = text[1:].partition(" ")
        args = args.strip()
        if name == "dream":
            await self._dream()
            return "continue"
        if name == "compact":
            await self._compact(args)
            return "continue"
        if name == "resume":
            await self._resume()
            return "continue"
        if name == "rewind":
            await self._rewind()
            return "continue"
        return self._handle_command(text)

    def _handle_command(self, text: str) -> TurnAction:
        from my_code_agent.interfaces.events import EVENT_ERROR, EVENT_TEXT, AgentEvent

        name, _, _args = text[1:].partition(" ")
        if name == "exit":
            self.close()
            return "exit"
        if name == "help":
            self.sink.emit(AgentEvent(kind=EVENT_TEXT, text=HELP_TEXT.strip()))
            return "continue"
        if name == "status":
            self._status()
            return "continue"
        if name == "new":
            self._new()
            return "continue"
        if name == "undo":
            self._undo()
            return "continue"
        if name == "jobs":
            self._jobs()
            return "continue"
        if name == "mode":
            self._mode(_args.strip())
            return "continue"
        if name == "agents":
            self._agents()
            return "continue"
        if name == "mcp":
            self._mcp()
            return "continue"
        if name == "memory":
            self._memory()
            return "continue"
        if name == "audit":
            self._audit()
            return "continue"
        if name == "api-detail":
            self._api_detail()
            return "continue"
        self.sink.emit(
            AgentEvent(
                kind=EVENT_ERROR,
                text=f"未知命令：/{name}，输入 /help 查看可用命令",
            )
        )
        return "continue"

    def _status(self) -> None:
        from my_code_agent.interfaces.events import EVENT_TEXT, AgentEvent

        used = context_tokens(self.session.history)
        threshold = compact_threshold()
        mode = self._permission_state.mode
        mcp = getattr(self, "_mcp_registry", None)
        mcp_line = mcp.format_status() if mcp is not None else "未配置"
        text = "\n".join(
            [
                f"session_id：{self.session.session_id}",
                f"模型：{self.session.model_name or self.settings.model}",
                f"累计 input_tokens：{self.session.input_tokens}  output_tokens：{self.session.output_tokens}",
                f"上下文估算：{used} / 自动压缩水位 {threshold}",
                f"权限模式：{mode}（{MODE_LABELS.get(mode, mode)}）",
                f"自动压缩失败：{self.session.compact_failures}",
                f"消息条数：{len(self.session.history)}",
                f"调用链：{self.paths.project_dir() / 'traces' / f'{self.session.session_id}.jsonl'}",
                "MCP（进程级，/new 与 /resume 不重连）：",
                mcp_line,
            ]
        )
        self.sink.emit(AgentEvent(kind=EVENT_TEXT, text=text))

    def _new(self) -> None:
        from my_code_agent.interfaces.events import EVENT_TEXT, AgentEvent

        old = self.session.session_id
        self._bind_session(str(uuid.uuid4()))
        self.sink.emit(
            AgentEvent(
                kind=EVENT_TEXT,
                text=f"已开始新会话 {self.session.session_id}（上一会话 {old}）。权限模式与 MCP 连接保留。",
            )
        )

    async def _resume(self) -> None:
        from my_code_agent.interfaces.events import EVENT_TEXT, AgentEvent

        rows = self._store.list_sessions()
        if not rows:
            self.sink.emit(AgentEvent(kind=EVENT_TEXT, text="当前项目没有可恢复的会话文件。"))
            return
        lines = ["选择要恢复的会话（输入序号，空行取消）："]
        for i, (sid, ts, prompt) in enumerate(rows, 1):
            snippet = prompt.replace("\n", " ")[:80]
            lines.append(f"{i}. {ts:%Y-%m-%d %H:%M}  {sid[:8]}…  {snippet}")
        self.sink.emit(AgentEvent(kind=EVENT_TEXT, text="\n".join(lines)))
        index = _stdin_index(len(rows))
        if index is None:
            self.sink.emit(AgentEvent(kind=EVENT_TEXT, text="已取消恢复。"))
            return
        sid, _, _ = rows[index]
        history = self._store.load(sid)
        self._bind_session(sid)
        self.session.history = history
        self.sink.emit(
            AgentEvent(
                kind=EVENT_TEXT,
                text=f"已恢复会话 {sid}，{len(history)} 条消息。MCP 未重连。",
            )
        )

    async def _rewind(self) -> None:
        from my_code_agent.interfaces.events import EVENT_TEXT, AgentEvent

        cps = list(reversed(self._file_history.checkpoints))
        if not cps:
            self.sink.emit(AgentEvent(kind=EVENT_TEXT, text="还没有检查点。"))
            return
        lines = ["选择检查点（输入序号，空行取消）："]
        for i, cp in enumerate(cps, 1):
            snippet = cp.prompt.replace("\n", " ")[:60]
            stats = self._file_history.turn_stats(cp)
            n = len(stats)
            lines.append(f"{i}. [{n} 个文件] {snippet}")
        self.sink.emit(AgentEvent(kind=EVENT_TEXT, text="\n".join(lines)))
        index = _stdin_index(len(cps))
        if index is None:
            self.sink.emit(AgentEvent(kind=EVENT_TEXT, text="已取消 rewind。"))
            return
        cp = cps[index]
        self.sink.emit(
            AgentEvent(
                kind=EVENT_TEXT,
                text="回退范围：1 对话+文件  2 仅对话  3 仅文件  4 取消",
            )
        )
        choice = _stdin_index(4)
        if choice is None or choice == 3:
            self.sink.emit(AgentEvent(kind=EVENT_TEXT, text="已取消 rewind。"))
            return
        if choice in (0, 1):
            self.session.history = self.session.history[: cp.history_index]
            self._store.rewrite(self.session.session_id, self.session.history)
            self.session.pending_input = cp.prompt
            self._file_history.drop_from(cp)
        if choice in (0, 2):
            changes = self._file_history.rewind_files(cp)
            for change in changes:
                self._read_file_state.forget(change.path)
        self.sink.emit(
            AgentEvent(
                kind=EVENT_TEXT,
                text="已回退。"
                + (f" 回填输入：{self.session.pending_input}" if self.session.pending_input else ""),
            )
        )

    async def _compact(self, extra: str) -> None:
        new_state = await run_compact(
            session=self.session,
            settings=self.settings,
            store=self._store,
            read_file_state=self._read_file_state,
            file_history=self._file_history,
            sink=self.sink,
            custom_instructions=extra,
        )
        if new_state is not None:
            self._read_file_state = new_state

    def _audit(self) -> None:
        from my_code_agent.interfaces.events import EVENT_TEXT, AgentEvent

        rows = read_recent(self.paths.project_dir(), self.session.session_id)
        self.sink.emit(AgentEvent(kind=EVENT_TEXT, text=format_recent(rows)))

    def _api_detail(self) -> None:
        from my_code_agent.interfaces.events import EVENT_TEXT, AgentEvent

        calls = self.session.last_api_calls or self._api_calls
        self.sink.emit(AgentEvent(kind=EVENT_TEXT, text=format_api_detail(calls)))

    def _undo(self) -> None:
        from my_code_agent.interfaces.events import EVENT_TEXT, AgentEvent

        op = self._file_history.rollback_last_op()
        if op is None:
            self.sink.emit(AgentEvent(kind=EVENT_TEXT, text="没有可撤销的写文件操作"))
            return
        self._read_file_state.forget(op.path)
        action = "已删除（当时文件不存在）" if op.created else "已恢复调用前内容"
        self.sink.emit(AgentEvent(kind=EVENT_TEXT, text=f"已撤销 {op.tool} → {op.path}（{action}）"))

    def _jobs(self) -> None:
        from my_code_agent.interfaces.events import EVENT_TEXT, AgentEvent

        jobs = [job for job in self._job_registry.list() if job.background]
        if not jobs:
            self.sink.emit(AgentEvent(kind=EVENT_TEXT, text="本会话还没有后台 job"))
            return
        lines = []
        for job in jobs:
            lines.append(f"{job.id} [{job.status}] {job.description}")
            lines.append(f"  日志：{job.log_path}")
        self.sink.emit(AgentEvent(kind=EVENT_TEXT, text="\n".join(lines)))

    def _mode(self, raw: str) -> None:
        from my_code_agent.interfaces.events import EVENT_ERROR, EVENT_TEXT, AgentEvent

        state = getattr(self, "_permission_state", None)
        if state is None:
            state = PermissionState()
            self._permission_state = state
        if not raw:
            mode = state.cycle_mode()
        elif raw in MODES:
            mode = state.set_mode(raw)
        else:
            self.sink.emit(
                AgentEvent(
                    kind=EVENT_ERROR,
                    text=f"未知权限模式：{raw}。可用：{', '.join(MODES)}",
                )
            )
            return
        label = MODE_LABELS.get(mode, mode)
        self.sink.emit(AgentEvent(kind=EVENT_TEXT, text=f"权限模式：{mode}（{label}）"))

    def _agents(self) -> None:
        from my_code_agent.interfaces.events import EVENT_TEXT, AgentEvent

        catalog = getattr(self, "_catalog", None)
        listing = catalog.format_listing() if catalog is not None else ""
        self.sink.emit(AgentEvent(kind=EVENT_TEXT, text=listing or "没有可用的子 Agent 类型"))

    def _mcp(self) -> None:
        from my_code_agent.interfaces.events import EVENT_TEXT, AgentEvent

        registry = getattr(self, "_mcp_registry", None)
        text = registry.format_status() if registry is not None else "未配置任何 MCP server。"
        self.sink.emit(AgentEvent(kind=EVENT_TEXT, text=text))

    def _memory(self) -> None:
        from my_code_agent.interfaces.events import EVENT_TEXT, AgentEvent

        store = getattr(self, "_memory_store", None)
        listing = store.format_listing() if store is not None else "记忆尚未初始化"
        self.sink.emit(AgentEvent(kind=EVENT_TEXT, text=listing))

    async def _dream(self) -> None:
        from my_code_agent.interfaces.events import EVENT_TEXT, AgentEvent

        bg = getattr(self, "_memory_bg", None)
        if bg is None:
            self.sink.emit(AgentEvent(kind=EVENT_TEXT, text="记忆后台未初始化"))
            return
        note = await bg.dream(self.session.history, force=True, session_id=self.session.session_id)
        self.sink.emit(AgentEvent(kind=EVENT_TEXT, text=note or "已触发整理"))

    async def drain_memory(self) -> None:
        bg = getattr(self, "_memory_bg", None)
        if bg is not None:
            await bg.drain()

    async def flush_sub_approvals(self) -> None:
        queue = getattr(self, "_approval_queue", None)
        port = getattr(self, "_approval", None)
        if queue is None or port is None:
            return
        while True:
            req = queue.pop()
            if req is None:
                return
            desc = getattr(req.job, "description", "")
            job_id = getattr(req.job, "id", "")
            choice = await port.prompt(
                req.tool_name,
                req.args,
                requester=f"sub agent「{desc}」（job {job_id}）请求：是否允许执行",
            )
            if not req.future.done():
                req.future.set_result(choice)


def _stdin_index(n: int) -> int | None:
    """读一个 1-based 序号，转成 0-based；空行或非法返回 None。"""
    try:
        raw = input().strip()
    except EOFError:
        return None
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError:
        return None
    if 1 <= value <= n:
        return value - 1
    return None
