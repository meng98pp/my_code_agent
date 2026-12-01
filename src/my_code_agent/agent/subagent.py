"""在 agent 型 job 里跑子 Agent：空白上下文，最终 JSON 写入 job.result。"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from pydantic_ai import Agent
from pydantic_ai.usage import UsageLimits
from pydantic_graph import End

from my_code_agent.core.approvals import BoundSubApproval
from my_code_agent.core.jobs import Job, JobRegistry
from my_code_agent.interfaces.tasking import (
    SubagentCircuitOpen,
    SubagentRuntime,
    TaskSpec,
    finalize_output,
    render_prompt,
)
from my_code_agent.interfaces.tools import AgentDeps
from my_code_agent.tool.file_state import ReadFileState

from .catalog import AgentType


async def run_subagent(atype: AgentType, spec: TaskSpec, job: Job, parent_deps: AgentDeps) -> None:
    """空白上下文跑完子 Agent，把 JSON 报告写入 job.result。不传 message_history。"""
    spec = spec.normalized()
    prompt = render_prompt(spec)
    runtime = SubagentRuntime(spec=spec)
    parent_jobs = parent_deps.job_registry
    root = getattr(parent_jobs, "root", None)
    # 子进程/后台命令挂在子注册表上，随本 job 结束一起杀
    sub_registry = JobRegistry(
        session_id=f"{parent_jobs.session_id}/{job.id}",
        root=root if root is not None else job.log_path.parent.parent.parent,
    )
    queue = getattr(parent_deps, "approval_queue", None)
    deps = replace(
        parent_deps,
        read_file_state=ReadFileState(),  # 与主会话的已读登记隔离
        tasks_store=None,
        job_registry=sub_registry,
        subagent_job=job,
        subagent_runtime=runtime,
        approval=BoundSubApproval(queue, job) if queue is not None else None,
        ask_user=None,
    )
    catalog = getattr(parent_deps, "catalog", None)
    agent = catalog.ensure_agent(atype) if catalog is not None else atype.agent
    log = open(job.log_path, "a", encoding="utf-8")
    log.write(f"=== sub agent {job.id}（{atype.name}）===\ngoal: {spec.goal}\n\n{prompt}\n\n")
    log.flush()
    raw = ""
    auto_review = False
    try:
        try:
            # 不传 history：子 Agent 只看见 render_prompt(spec)
            async with agent.iter(
                prompt,
                deps=deps,
                usage_limits=UsageLimits(request_limit=spec.max_requests),
            ) as run:
                node = run.next_node
                while not isinstance(node, End):
                    if runtime.degraded:
                        break
                    try:
                        node = await run.next(node)
                    except SubagentCircuitOpen:
                        break
                    except Exception as exc:
                        if "UsageLimit" in type(exc).__name__:
                            runtime.trip("request_limit")
                            runtime.last_error = str(exc)
                            break
                        raise
                    # 每轮模型回复：记日志，并判断是否空转熔断
                    if Agent.is_call_tools_node(node):
                        has_tools = False
                        texts: list[str] = []
                        for part in node.model_response.parts:
                            _log_part(log, part)
                            kind = getattr(part, "part_kind", "")
                            if kind == "tool-call":
                                has_tools = True
                            elif kind == "text":
                                texts.append(str(part.content or ""))
                        if runtime.note_model_turn(has_tools=has_tools, text="\n".join(texts)):
                            break
                    elif Agent.is_model_request_node(node):
                        for part in node.request.parts:
                            kind = getattr(part, "part_kind", "")
                            if kind in ("tool-return", "retry-prompt"):
                                _log_part(log, part)
                            if kind == "retry-prompt" and runtime.note_error(
                                _squash(getattr(part, "content", ""), 200)
                            ):
                                break
                if not runtime.degraded:
                    raw = (run.result.output if run.result else None) or ""
        except SubagentCircuitOpen:
            pass
        job.result = finalize_output(atype.name, raw, runtime)#最终报告，兜底，填充合法json
        if runtime.degraded:
            job.degraded = True
            if job.status == "running":
                job.status = "failed"
        log.write(f"=== 最终报告 ===\n{job.result}\n")
        if runtime.degraded:
            log.write(f"=== 已降级（{runtime.degrade_reason}）===\n")
        # general 改过文件则自动再派只读 review
        auto_review = (
            atype.name == "general"
            and not runtime.degraded
            and any(step in ("write_file", "edit_file") for step in runtime.steps)
        )
    finally:
        if job.status == "killed":
            log.write("=== 已被终止 ===\n")
        log.close()
        sub_registry.shutdown()
    if auto_review:
        from my_code_agent.tool.review import spawn_review_job

        await spawn_review_job(parent_deps, description="auto-review")


def _squash(text: Any, limit: int) -> str:
    compact = " ".join(str(text)[: limit * 4].split())
    return compact if len(compact) <= limit else compact[:limit] + "..."


def _format_part(part: Any) -> str | None:
    kind = getattr(part, "part_kind", "")
    if kind == "text":
        return f"● {part.content}"
    if kind == "thinking":
        return f"✻ {part.content}"
    if kind == "tool-call":
        return f"⏺ {part.tool_name}({_squash(part.args, 200)})"
    if kind == "tool-return":
        return f"✔ {part.tool_name} -> {_squash(part.content, 500)}"
    if kind == "retry-prompt":
        return f"✘ {part.tool_name}: {_squash(part.content, 200)}"
    return None


def _log_part(log: Any, part: Any) -> None:
    line = _format_part(part)
    if line is None:
        return
    log.write(line + "\n\n")
    log.flush()
