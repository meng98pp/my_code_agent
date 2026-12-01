"""enter_plan_mode / exit_plan_mode。模式写在 deps.permission_state。"""

from __future__ import annotations

from typing import Any

from pydantic_ai import RunContext

from my_code_agent.interfaces.tools import ToolSpec
from my_code_agent.safety.permissions import PLAN

from .registry import ToolRegistry


def enter_plan_mode(ctx: RunContext[Any]) -> str:
    """进入 plan 模式：先只读调研、把方案写进 plan 文件，批准后再改代码。

    适合新功能、多种方案取舍、要改多个文件、或需求还不清楚。
    改错别字、几行修补、用户已给出步骤、纯查询不要用。
    """
    state = getattr(ctx.deps, "permission_state", None)
    if state is None:
        return "当前没有权限状态，无法进入 plan 模式。"
    if state.mode == PLAN:
        return "当前已经处于 plan 模式。"
    plan_file = ctx.deps.plan_file
    if plan_file is not None:
        plan_file.parent.mkdir(parents=True, exist_ok=True)
    state.set_mode(PLAN)
    path = plan_file if plan_file is not None else "plan 文件"
    return (
        f"已进入 plan 模式。接下来只读探索，把计划写进 {path}。"
        "用户批准之前不要修改项目文件。"
    )


async def exit_plan_mode(ctx: RunContext[Any]) -> str:
    """计划写进 plan 文件后调用，请用户审批。不接收计划正文，直接读文件。

    只在需要写代码的规划结束时用；纯调研不要调用。
    """
    state = getattr(ctx.deps, "permission_state", None)
    if state is None or state.mode != PLAN:
        return "当前不在 plan 模式。如果计划已经批准，直接继续实施。"
    plan_file = ctx.deps.plan_file
    if plan_file is None:
        return "没有 plan 文件路径，无法提交审批。"
    plan = plan_file.read_text(encoding="utf-8").strip() if plan_file.exists() else ""
    if not plan:
        return f"plan 文件 {plan_file} 还是空的，先把计划写进去，再调用 exit_plan_mode。"
    port = getattr(ctx.deps, "plan_approval", None)
    if port is None:
        return "当前没有计划审批入口。仍处于 plan 模式，请等用户指示。"
    choice, feedback = await port.prompt(plan, plan_file)
    if choice == "approve":
        state.set_mode(state.pre_plan_mode)
        return (
            "用户批准了你的计划，现在可以开始写代码了。"
            "步骤较多的话，先用 task_create 把计划拆成 task。\n\n"
            f"计划保存在 {plan_file}，实施过程中可以随时回看。\n\n"
            f"## 批准的计划\n{plan}"
        )
    if feedback:
        return (
            "用户没有批准这份计划，仍处于 plan 模式。"
            f"用户的修改意见：\n{feedback}\n"
            "请据此修改 plan 文件，再调用 exit_plan_mode 重新提交。"
        )
    return "用户没有批准这份计划，仍处于 plan 模式。请停下来，等用户告诉你接下来怎么做。"


def register(registry: ToolRegistry) -> None:
    registry.add(
        ToolSpec(
            name="enter_plan_mode",
            handler=enter_plan_mode,
            readonly=True,
            description="进入只读规划模式。",
        )
    )
    registry.add(
        ToolSpec(
            name="exit_plan_mode",
            handler=exit_plan_mode,
            readonly=True,
            description="提交 plan 文件请用户审批。",
        )
    )
