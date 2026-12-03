"""子 Agent 的权限关卡与熔断。审批走 deps.approval（排队端口）。"""

from __future__ import annotations

from pydantic_ai.capabilities import Hooks

from my_code_agent.interfaces.tasking import SubagentCircuitOpen
from my_code_agent.safety.gate import apply_tool_permission
from my_code_agent.session.trace import emit_model_request, emit_model_response, emit_tool_result


def subagent_hooks() -> Hooks:
    """与主 hook 共用权限关卡，额外把成功/失败记进 SubagentRuntime 以便熔断。"""
    hooks = Hooks()

    @hooks.on.before_model_request
    async def _trace_request(ctx, request_context):
        emit_model_request(getattr(ctx, "deps", None), request_context)
        return request_context

    @hooks.on.after_model_request
    async def _trace_response(ctx, *, request_context, response):
        emit_model_response(getattr(ctx, "deps", None), response)
        return response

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
        text = f"工具执行出错：{type(error).__name__}: {error}"
        emit_tool_result(getattr(ctx, "deps", None), call.tool_name, executed=False, result=text)
        return text

    return hooks
