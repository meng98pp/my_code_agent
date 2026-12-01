"""挂在 Agent 上的权限关卡。不 import ui。"""

from __future__ import annotations

from pydantic_ai.capabilities import Hooks

from my_code_agent.safety.gate import apply_tool_permission


def permission_hooks() -> Hooks:
    """主 Agent 的 wrap_tool_execute：框架在真正跑工具前调用。"""
    hooks = Hooks()

    @hooks.on.tool_execute
    async def _check_permission(ctx, *, call, tool_def, args, handler):
        # handler 是框架包好的「继续执行」；不调用它就等于拦住这次 tool call
        return await apply_tool_permission(
            ctx.deps,
            getattr(ctx, "messages", None),
            call.tool_name,
            args,
            handler,
        )

    @hooks.on.tool_execute_error
    async def _handle_tool_error(ctx, *, call, tool_def, args, error):
        return f"工具执行出错：{type(error).__name__}: {error}"

    return hooks
