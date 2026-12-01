"""子 Agent 的权限关卡与熔断。审批走 deps.approval（排队端口）。"""

from __future__ import annotations

from pydantic_ai.capabilities import Hooks

from my_code_agent.interfaces.tasking import SubagentCircuitOpen
from my_code_agent.safety.gate import apply_tool_permission


def subagent_hooks() -> Hooks:
    """与主 hook 共用权限关卡，额外把成功/失败记进 SubagentRuntime 以便熔断。"""
    hooks = Hooks()

    @hooks.on.tool_execute
    async def _check_permission(ctx, *, call, tool_def, args, handler):
        async def tracked(inner_args):
            # 权限放行之后才统计；读字节超预算会熔断
            result = await handler(inner_args)
            runtime = getattr(ctx.deps, "subagent_runtime", None)
            if runtime is None:
                return result
            runtime.note_tool_success(call.tool_name)
            if call.tool_name == "read_file":
                nbytes = len(result) if isinstance(result, str) else 0
                args_map = inner_args if isinstance(inner_args, dict) else {}
                path = str(args_map.get("path", "") if isinstance(args_map, dict) else "")
                if not path:
                    dump = getattr(inner_args, "model_dump", None)
                    if callable(dump):
                        path = str(dump().get("path", ""))
                if runtime.note_read(path, nbytes):
                    raise SubagentCircuitOpen(runtime.degrade_reason)
            return result

        return await apply_tool_permission(
            ctx.deps,
            getattr(ctx, "messages", None),
            call.tool_name,
            args,
            tracked,
        )

    @hooks.on.tool_execute_error
    async def _handle_tool_error(ctx, *, call, tool_def, args, error):
        if isinstance(error, SubagentCircuitOpen):
            raise error
        runtime = getattr(ctx.deps, "subagent_runtime", None)
        if runtime is not None and runtime.note_error(f"{type(error).__name__}: {error}"):
            raise SubagentCircuitOpen(runtime.degrade_reason)
        return f"工具执行出错：{type(error).__name__}: {error}"

    return hooks
