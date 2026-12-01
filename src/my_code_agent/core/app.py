"""一轮输入的编排。L3f 接入子 Agent / review；仍无压缩 / @ / 记忆 / jsonl。"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Literal

from my_code_agent.agent import AgentCatalog, PydanticAgentRunner, build_agent
from my_code_agent.config import AppPaths, Settings
from my_code_agent.interfaces.ask import AskUserPort, PlanApprovalPort
from my_code_agent.interfaces.events import EventSink
from my_code_agent.interfaces.permissions import MODES, ApprovalPort
from my_code_agent.interfaces.session_types import Session
from my_code_agent.interfaces.tasking import DispatchLedger
from my_code_agent.interfaces.tools import AgentDeps
from my_code_agent.llm.classifier import classify
from my_code_agent.safety.path_policy import writable_roots
from my_code_agent.safety.permissions import MODE_LABELS, PermissionState
from my_code_agent.session import FileHistory, TasksStore
from my_code_agent.tool import ReadFileState, bootstrap_tools

from .approvals import ApprovalQueue
from .jobs import JobRegistry

TurnAction = Literal["ok", "exit", "continue"]

HELP_TEXT = """可用命令（L3f）：
  /help    显示本说明
  /exit    退出
  /undo    撤销最近一次 write_file / edit_file
  /jobs    列出后台 job
  /mode    循环切换权限；也可 /mode default|acceptEdits|plan|auto|bypass
  /agents  列出可派出的子 Agent 类型
本层另有 run_agent、review_code。子 Agent 不能再派子 Agent。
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
        self.session = Session(
            session_id=str(uuid.uuid4()),
            model_name=settings.model,
        )
        self._read_file_state = ReadFileState()
        self._file_history = FileHistory(self.session.session_id, root=paths.project_dir())
        self._job_registry = JobRegistry(self.session.session_id, root=paths.home)
        self._permission_state = PermissionState()
        self._approval = approval
        self._ask_user = ask_user
        self._plan_approval = plan_approval
        self._tasks_store = TasksStore(
            self.session.session_id,
            root=paths.tasks_dir(self.session.session_id),
        )
        paths.plans_dir().mkdir(parents=True, exist_ok=True)
        self._dispatch_ledger = DispatchLedger()
        self._approval_queue = ApprovalQueue()
        self._catalog = AgentCatalog(settings)
        registry = bootstrap_tools()
        self._self_checks = registry.self_checks()
        # Agent 只建一次；每轮通过 deps 注入本会话状态
        self._runner = PydanticAgentRunner(
            build_agent(
                settings,
                tools=registry.as_pydantic_tools(),
                agent_listing=self._catalog.format_listing,
            ),
            sink=sink,
        )

    async def handle_line(self, raw: str) -> TurnAction:
        """空行忽略；/ 开头走命令；其余作为一轮用户输入跑模型。"""
        text = raw.strip()
        if not text:
            return "continue"
        if text.startswith("/"):
            return self._handle_command(text)
        # 每轮 new 一份 deps；ReadFileState / jobs / 权限等对象挂在 App 上跨轮存活
        ctx = AgentDeps(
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
        )
        await self._runner.run_turn(text, self.session, ctx)#一次run
        await self.flush_sub_approvals()  # 本轮内子 Agent 排队的审批，现在才问人
        return "ok"

    def task_panel_text(self) -> str:
        store = getattr(self, "_tasks_store", None)
        if store is None:
            return ""
        return store.format_panel()

    def close(self) -> None:
        registry = getattr(self, "_job_registry", None)
        if registry is not None:
            registry.shutdown()

    def _handle_command(self, text: str) -> TurnAction:
        from my_code_agent.interfaces.events import EVENT_ERROR, EVENT_TEXT, AgentEvent

        name, _, _args = text[1:].partition(" ")
        if name == "exit":
            self.close()
            return "exit"
        if name == "help":
            self.sink.emit(AgentEvent(kind=EVENT_TEXT, text=HELP_TEXT.strip()))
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
        self.sink.emit(
            AgentEvent(
                kind=EVENT_ERROR,
                text=f"未知命令：/{name}，输入 /help 查看可用命令",
            )
        )
        return "continue"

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

    async def flush_sub_approvals(self) -> None:
        """把子 Agent 冒泡的 ask 用主界面 stdin 问完，结果写回 future。"""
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
