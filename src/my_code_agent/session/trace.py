"""模型 / 工具逐步调用链：一步一行 JSONL。

路径：{CODE_AGENT_HOME}/projects/<cwd 转码>/traces/<session_id>.jsonl
不记思考增量、不记完整文件正文。
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from my_code_agent.safety.audit import slim_args

PREVIEW_CHARS = 200


def trace_path(project_dir: Path, session_id: str) -> Path:
    return Path(project_dir) / "traces" / f"{session_id}.jsonl"


def preview(value: Any, limit: int = PREVIEW_CHARS) -> str:
    text = str(value).replace("\n", " ")
    if len(text) > limit:
        return text[:limit] + f"...({len(text)} chars)"
    return text


class CallTrace:
    """会话级 append-only 调用链。deps.trace 指向本对象。"""

    def __init__(self, project_dir: Path, session_id: str) -> None:
        self.project_dir = Path(project_dir)
        self.session_id = session_id

    def rebind(self, session_id: str) -> None:
        self.session_id = session_id

    def emit(self, kind: str, *, actor: str = "main", **fields: Any) -> None:
        record = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "session_id": self.session_id,
            "actor": actor,
            "kind": kind,
        }
        record.update(fields)
        path = trace_path(self.project_dir, self.session_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")


def _actor(deps: Any) -> str:
    job = getattr(deps, "subagent_job", None)
    if job is not None:
        return f"sub:{getattr(job, 'id', '')}"
    return "main"


def emit(deps: Any, kind: str, **fields: Any) -> None:
    if deps is None:
        return
    log = getattr(deps, "trace", None)
    if log is None:
        return
    log.emit(kind, actor=_actor(deps), **fields)


def emit_model_request(deps: Any, request_context: Any) -> None:
    msgs = list(getattr(request_context, "messages", ()) or ())
    try:
        tools = [t.name for t in request_context.model_request_parameters.function_tools]
    except AttributeError:
        tools = []
    model = getattr(getattr(request_context, "model", None), "model_name", "") or ""
    emit(
        deps,
        "model_request",
        model=str(model),
        messages_count=len(msgs),
        tools=tools,
    )


def emit_model_response(deps: Any, response: Any) -> None:
    parts = getattr(response, "parts", ()) or ()
    usage = getattr(response, "usage", None)
    emit(
        deps,
        "model_response",
        finish_reason=str(getattr(response, "finish_reason", "") or "unknown"),
        parts=[getattr(p, "part_kind", "") for p in parts],
        input_tokens=int(getattr(usage, "input_tokens", 0) or 0) if usage is not None else 0,
        output_tokens=int(getattr(usage, "output_tokens", 0) or 0) if usage is not None else 0,
    )


def emit_tool_call(deps: Any, tool_name: str, args: dict | None) -> None:
    emit(deps, "tool_call", tool=tool_name, args=slim_args(args or {}))


def emit_tool_result(deps: Any, tool_name: str, *, executed: bool, result: Any) -> None:
    emit(
        deps,
        "tool_result",
        tool=tool_name,
        executed=executed,
        preview=preview(result),
    )
