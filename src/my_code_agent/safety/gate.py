"""工具执行前的统一关卡。agent hook 只调用这里，不 import ui。"""

from __future__ import annotations

import os
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from my_code_agent.interfaces.events import EVENT_PERMISSION, AgentEvent
from my_code_agent.interfaces.permissions import PermissionDecision
from my_code_agent.safety import audit
from my_code_agent.session.trace import emit_tool_call, emit_tool_result
from my_code_agent.safety.permissions import (
    AUTO,
    PermissionState,
    compute_decision,
    denial_message,
)


def _as_dict(args: Any) -> dict[str, Any]:
    if isinstance(args, Mapping):
        return dict(args)
    dump = getattr(args, "model_dump", None)
    if callable(dump):
        return dict(dump())
    return {}


def _audit_actor(deps: Any) -> str:
    job = getattr(deps, "subagent_job", None)
    if job is not None:
        return f"sub:{getattr(job, 'id', '')}"
    return "main"


def _write_audit(
    deps: Any,
    tool_name: str,
    args_map: dict[str, Any],
    *,
    decision: PermissionDecision,
    classifier_info: dict | None,
    human: str | None,
    executed: bool,
    op_id: str | None = None,
) -> None:
    cwd = os.getcwd() if tool_name in ("run_command", "monitor") else None
    state: PermissionState = getattr(deps, "permission_state", None) or PermissionState()
    audit.append(
        getattr(deps, "audit_root", None),
        getattr(deps, "session_id", "") or "",
        actor=_audit_actor(deps),
        tool=tool_name,
        args=args_map,
        mode=state.mode,
        rule=decision.rule,
        classifier=classifier_info,
        human=human,
        executed=executed,
        op_id=op_id,
        cwd=cwd,
    )


async def apply_tool_permission(
    deps: Any,
    messages: Any,
    tool_name: str,
    args: Any,
    handler: Callable[[Any], Awaitable[Any]],
) -> Any:
    """执行前关卡：deny/ask 直接返回字符串当 tool result；allow 才调用 handler。"""
    args_map = _as_dict(args)
    state: PermissionState = getattr(deps, "permission_state", None) or PermissionState()
    decision = compute_decision(
        tool_name,
        args_map,
        state,
        plan_file=getattr(deps, "plan_file", None),
        roots=list(getattr(deps, "writable_roots", None) or ()),
        self_checks=getattr(deps, "self_checks", None) or {},
        memory_root=getattr(deps, "memory_root", None),
    )
    sink = getattr(deps, "sink", None)
    classifier_info: dict | None = None
    human: str | None = None
    emit_tool_call(deps, tool_name, args_map)

    if decision.action == "deny":
        _write_audit(
            deps,
            tool_name,
            args_map,
            decision=decision,
            classifier_info=None,
            human=None,
            executed=False,
        )
        msg = denial_message(tool_name, decision)
        emit_tool_result(deps, tool_name, executed=False, result=msg)
        return msg

    if decision.action == "ask" and state.mode == AUTO:
        _emit(sink, f"正在请 LLM 审查 {tool_name}...")
        classify_fn = getattr(deps, "classifier", None)
        if classify_fn is None:
            verdict = {
                "should_block": True,
                "reason": "classifier 未配置，回退人工审批",
                "error": True,
            }
        else:
            verdict = await classify_fn(
                messages or [],
                tool_name,
                args_map,
                settings=getattr(deps, "settings", None),
            )
        classifier_info = {k: verdict[k] for k in ("should_block", "reason") if k in verdict}
        if verdict.get("error"):
            classifier_info["error"] = True
            _emit(sink, str(verdict.get("reason") or "classifier 出错，回退人工审批"))
        elif not verdict.get("should_block"):
            _emit(sink, f"放行：{verdict.get('reason', '')}")
            return await _execute(
                deps,
                tool_name,
                args,
                args_map,
                handler,
                PermissionDecision("allow", "allow:classifier", verdict.get("reason")),
                classifier_info,
                human,
            )
        else:
            _emit(sink, f"拦截：{verdict.get('reason', '')}")
            blocked = PermissionDecision("deny", "deny:classifier", verdict.get("reason"))
            _write_audit(
                deps,
                tool_name,
                args_map,
                decision=blocked,
                classifier_info=classifier_info,
                human=None,
                executed=False,
            )
            msg = (
                f"安全检查拦截了这次 {tool_name} 调用，没有执行。"
                f"拦截理由：{verdict.get('reason', '')}。"
                "不要尝试绕过拦截，请停下来向用户说明情况，由用户决定接下来该怎么做。"
            )
            emit_tool_result(deps, tool_name, executed=False, result=msg)
            return msg

    if decision.action == "ask":
        port = getattr(deps, "approval", None)
        if port is None:
            denied = PermissionDecision("deny", "deny:no_approval", "当前没有审批入口，拒绝执行")
            _write_audit(
                deps,
                tool_name,
                args_map,
                decision=denied,
                classifier_info=classifier_info,
                human=None,
                executed=False,
            )
            msg = denial_message(tool_name, denied)
            emit_tool_result(deps, tool_name, executed=False, result=msg)
            return msg
        choice = await port.prompt(tool_name, args_map)
        human = choice
        if choice == "always":
            state.session_allowed.add(tool_name)
        if choice in ("once", "always"):
            return await _execute(
                deps,
                tool_name,
                args,
                args_map,
                handler,
                PermissionDecision("allow", f"allow:human_{choice}", None),
                classifier_info,
                human,
            )
        _write_audit(
            deps,
            tool_name,
            args_map,
            decision=decision,
            classifier_info=classifier_info,
            human=human,
            executed=False,
        )
        msg = (
            f"用户拒绝了对 {tool_name} 的调用，这次调用没有执行。"
            "请停下手上的事，等用户告诉你接下来该怎么做。"
        )
        emit_tool_result(deps, tool_name, executed=False, result=msg)
        return msg

    return await _execute(deps, tool_name, args, args_map, handler, decision, classifier_info, human)


async def _execute(
    deps: Any,
    tool_name: str,
    args: Any,
    args_map: dict[str, Any],
    handler: Callable[[Any], Awaitable[Any]],
    decision: PermissionDecision,
    classifier_info: dict | None,
    human: str | None,
) -> Any:
    """放行后才进入真正的工具函数（或子 Agent 包过的 tracked handler）。"""
    if hasattr(deps, "last_decision_source"):
        deps.last_decision_source = decision.rule or ""
    if hasattr(deps, "last_op_id"):
        deps.last_op_id = None
    result = await handler(args)
    _write_audit(
        deps,
        tool_name,
        args_map,
        decision=decision,
        classifier_info=classifier_info,
        human=human,
        executed=True,
        op_id=getattr(deps, "last_op_id", None),
    )
    emit_tool_result(deps, tool_name, executed=True, result=result)
    return result


def _emit(sink: Any, text: str) -> None:
    if sink is None or not text:
        return
    sink.emit(AgentEvent(kind=EVENT_PERMISSION, text=text))
