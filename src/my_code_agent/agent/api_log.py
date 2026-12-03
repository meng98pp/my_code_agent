"""本轮模型请求元数据，供 /api-detail。挂在 deps 上，不是进程全局。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class ApiCall:
    model: str
    messages_count: int
    last_part: Any
    tools: list
    finish_reason: str = ""
    parts_kinds: list = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0


def format_api_detail(calls: list[ApiCall]) -> str:
    if not calls:
        return "本轮还没有模型请求记录。"
    lines = [f"本轮模型请求 {len(calls)} 次"]
    for i, call in enumerate(calls, 1):
        last = getattr(call.last_part, "part_kind", None) or type(call.last_part).__name__
        tools = ",".join(str(t) for t in call.tools) or "(无)"
        lines.append(
            f"#{i} model={call.model} messages={call.messages_count} "
            f"last_part={last} tools={tools} finish={call.finish_reason or '?'} "
            f"in={call.input_tokens} out={call.output_tokens}"
        )
    return "\n".join(lines)
