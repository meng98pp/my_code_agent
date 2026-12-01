"""run_agent：把 TaskSpec 交给后台子 Agent。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.exceptions import ModelRetry

from my_code_agent.agent.subagent import run_subagent
from my_code_agent.interfaces.tasking import MAX_DISPATCHES_PER_GOAL, MAX_FOCUS_PATHS, REQUEST_LIMITS, TaskSpec
from my_code_agent.interfaces.tools import ToolSpec
from my_code_agent.safety.path_policy import check_write

from .registry import ToolRegistry
from .shell import _background_notice


async def run_agent(
    ctx: RunContext[Any],
    description: str,
    goal: str,
    agent_type: str = "general",
    question: str = "",
    focus_paths: list[str] | None = None,
    constraints: list[str] | None = None,
    parent_summary: str = "",
) -> str:
    """把任务委托给子 Agent。它在空白上下文里工作，只把最终 JSON 报告交回。

    focus_paths 只传路径，不要贴文件正文。parent_summary 只写必要背景，超长会截断。
    一律后台运行。若通知里 <degraded>true</degraded>，必须你自己接手或 ask_user_question，
    禁止用同一个 goal 立刻再派。

    Args:
        description: 3–5 个词，显示在 job 列表
        goal: 一句话目标
        agent_type: 子 Agent 类型
        question: explore/plan 要回答的问题
        focus_paths: 路径句柄，最多 8 个，必须在可写根内
        constraints: 额外约束
        parent_summary: 最小背景（超过 500 字截断）
    """
    catalog = getattr(ctx.deps, "catalog", None)
    if catalog is None:
        raise ModelRetry("当前会话没有子 Agent 目录")
    atype = catalog.get(agent_type)
    if atype is None:
        available = ", ".join(t.name for t in catalog.list())
        raise ModelRetry(f"agent 类型 {agent_type} 不存在，可用类型：{available}")
    goal = (goal or "").strip()
    if not goal:
        raise ModelRetry("goal 不能为空：用一句话说明子 Agent 要完成什么")
    paths = _validate_focus_paths(focus_paths or [], ctx.deps)
    spec = TaskSpec(
        goal=goal,
        agent_type=atype.name,
        question=question or "",
        focus_paths=paths,
        constraints=list(constraints or []),
        parent_summary=parent_summary or "",
        max_requests=REQUEST_LIMITS.get(atype.name, REQUEST_LIMITS["general"]),
    ).normalized()
    ledger = getattr(ctx.deps, "dispatch_ledger", None)
    session_id = ctx.deps.session_id
    if ledger is not None and ledger.would_exceed(session_id, spec):
        raise ModelRetry(
            f"同一个 goal 已派过 {MAX_DISPATCHES_PER_GOAL} 次，不要再派。"
            "请你接手剩余工作，或用 ask_user_question 问用户。"
        )
    if ledger is not None:
        ledger.register(session_id, spec)
    registry = ctx.deps.job_registry
    if registry is None:
        raise ModelRetry("当前会话没有 job 注册表")
    job = await registry.spawn_agent(
        description,
        lambda spawned: run_subagent(atype, spec, spawned, ctx.deps),
    )
    return _background_notice(
        job,
        f"sub agent 已在后台开始工作，job id: {job.id}，完成通知会在 <result> 字段附带 JSON 报告",
    )


def _validate_focus_paths(paths: list[str], deps: Any) -> list[str]:
    if len(paths) > MAX_FOCUS_PATHS:
        raise ModelRetry(f"focus_paths 最多 {MAX_FOCUS_PATHS} 个，请只传当前任务真正需要的路径")
    roots = list(getattr(deps, "writable_roots", None) or ())
    cleaned: list[str] = []
    for raw in paths:
        path = str(raw).strip()
        if not path:
            continue
        verdict = check_write(path, roots=roots)
        if verdict.action == "deny":
            raise ModelRetry(f"focus_paths 含非法路径 {path}：{verdict.reason}")
        cleaned.append(str(Path(path).expanduser().resolve()))
    return cleaned


def register(registry: ToolRegistry) -> None:
    registry.add(
        ToolSpec(
            name="run_agent",
            handler=run_agent,
            readonly=True,
            description="派一个后台子 Agent 执行独立任务。",
        )
    )
