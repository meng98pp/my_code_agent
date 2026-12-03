"""主 Agent hooks：权限、API 元数据、5xx/网络重试。不 import ui。

pydantic-ai 每轮 `iter` 大致是：

    用户输入
      → [ModelRequestNode] 调模型
          1. before_model_request   请求发出前，可改 request_context
          2. model_request (wrap)   包住真正的 HTTP；handler(...) 才是一次 API
          3. after_model_request    成功返回后，可改 response
      → [CallToolsNode] 若回复里有 tool_call
          4. tool_execute (wrap)    每个工具调用一次；handler(args) 才执行工具
          5. tool_execute_error     工具抛错且未被吃掉时，把异常变成 tool result
      → 再回到步骤 1，直到模型不再调工具（End）

同一轮里 1–3 可能发生多次（每多一轮「模型→工具」就多一次）。
压缩 / classifier / 记忆挑选走旁路 Agent，不一定挂这套 hooks。
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from pydantic_ai.capabilities import Hooks
from pydantic_ai.exceptions import ModelAPIError, ModelHTTPError

from my_code_agent.agent.api_log import ApiCall
from my_code_agent.safety.gate import apply_tool_permission
from my_code_agent.session.trace import emit, emit_model_request, emit_model_response, emit_tool_result

MAX_RETRIES = 3


async def retry_model_request(
    handler: Callable[..., Awaitable[Any]],
    request_context: Any,
    *,
    max_retries: int = MAX_RETRIES,
    sleeper: Callable[[float], Awaitable[Any]] | None = None,
    on_retry: Callable[[str], None] | None = None,
) -> Any:
    """5xx 与 ModelAPIError 指数退避最多 3 次；4xx 立刻失败。"""
    sleep = sleeper or asyncio.sleep
    for attempt in range(max_retries + 1):
        try:
            return await handler(request_context)
        except ModelHTTPError as exc:
            status = int(getattr(exc, "status_code", 0) or 0)
            if status < 500:
                raise
            if attempt >= max_retries:
                raise
            wait = 2**attempt
            if on_retry:
                on_retry(f"HTTP {status}，{wait}s 后重试（{attempt + 1}/{max_retries}）")
            await sleep(wait)
        except ModelAPIError:
            if attempt >= max_retries:
                raise
            wait = 2**attempt
            if on_retry:
                on_retry(f"网络失败，{wait}s 后重试（{attempt + 1}/{max_retries}）")
            await sleep(wait)


def permission_hooks() -> Hooks:
    hooks = Hooks()

    @hooks.on.before_model_request
    async def _record_request(ctx, request_context):
        """每次即将调用模型 API 之前（HTTP 发出前）。

        时机：ModelRequestNode 里，wrap 的 handler 之前。
        一轮对话里模型每想「再说一句 / 再调一轮工具」就会进一次。
        返回值会替换发给模型的 request_context（可改 messages）。
        """
        deps = getattr(ctx, "deps", None)
        emit_model_request(deps, request_context)
        log = getattr(deps, "api_calls", None)
        if log is None:
            return request_context
        msgs = list(getattr(request_context, "messages", ()) or ())
        last_part = msgs[-1].parts[-1] if msgs and getattr(msgs[-1], "parts", None) else None
        try:
            tool_names = [t.name for t in request_context.model_request_parameters.function_tools]
        except AttributeError:
            tool_names = []
        model = getattr(getattr(request_context, "model", None), "model_name", "") or ""
        log.append(
            ApiCall(
                model=str(model),
                messages_count=len(msgs),
                last_part=last_part,
                tools=tool_names,
            )
        )
        return request_context

    @hooks.on.after_model_request
    async def _record_response(ctx, *, request_context, response):
        """模型 API 成功返回之后（含 wrap 内部重试成功的那一次）。

        时机：handler 返回 response 之后、框架把回复写进 history 之前。
        HTTP 一直失败则进不到这里。返回值替换 response。
        """
        deps = getattr(ctx, "deps", None)
        emit_model_response(deps, response)
        log = getattr(deps, "api_calls", None)
        if log:
            call = log[-1]
            call.finish_reason = str(getattr(response, "finish_reason", "") or "unknown")
            parts = getattr(response, "parts", ()) or ()
            call.parts_kinds = [getattr(p, "part_kind", "") for p in parts]
            usage = getattr(response, "usage", None)
            if usage is not None:
                call.input_tokens = int(getattr(usage, "input_tokens", 0) or 0)
                call.output_tokens = int(getattr(usage, "output_tokens", 0) or 0)
        return response

    @hooks.on.model_request
    async def _retry_on_error(ctx, *, request_context, handler):
        """包住真正的模型 HTTP 调用（wrap）。

        时机：before_model_request 之后、after_model_request 之前。
        必须 `await handler(request_context)` 才会发请求。
        重试在这个 wrap 里循环，before/after 各只对应这一次逻辑请求，不会每 retry 再跑一遍。
        """
        sink = getattr(getattr(ctx, "deps", None), "sink", None)

        def _note(text: str) -> None:
            emit(getattr(ctx, "deps", None), "model_retry", detail=text)
            if sink is not None:
                from my_code_agent.interfaces.events import EVENT_TEXT, AgentEvent

                sink.emit(AgentEvent(kind=EVENT_TEXT, text=text))

        return await retry_model_request(handler, request_context, on_retry=_note)

    @hooks.on.tool_execute
    async def _check_permission(ctx, *, call, tool_def, args, handler):
        """每个 tool_call 真正执行之前（wrap）。

        时机：模型回复里出现 tool_call，框架进入 CallToolsNode 之后、工具函数之前。
        同一轮多个工具会各进一次。必须 `await handler(args)` 才会跑工具；
        不调用就等于拦住，返回值会当成 tool result 回给模型。
        """
        return await apply_tool_permission(
            ctx.deps,
            getattr(ctx, "messages", None),
            call.tool_name,
            args,
            handler,
        )

    @hooks.on.tool_execute_error
    async def _handle_tool_error(ctx, *, call, tool_def, args, error):
        """工具函数（或 wrap 里 handler 之后）抛出未捕获异常时。

        时机：tool_execute 已经放行并调用了 handler，工具内部出错。
        返回字符串则当作 tool result，对话继续；再 raise 会打断这一轮 iter。
        """
        text = f"工具执行出错：{type(error).__name__}: {error}"
        emit_tool_result(getattr(ctx, "deps", None), call.tool_name, executed=False, result=text)
        return text

    return hooks
