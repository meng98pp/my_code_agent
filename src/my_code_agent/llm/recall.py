"""旁路 LLM 挑选记忆文件名。出错返回空列表（fail-open）。本模块不 import memory。"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

SELECT_SYSTEM = """你在为编程助手挑选记忆。用户消息是最新输入，后面是记忆清单（文件名、类型、日期、描述）。
只返回处理这条输入明确有用的文件名，最多 5 个。凭名字和描述拿不准就不要选。没有就空列表。
只输出 JSON：{"selected_memories": ["文件名", ...]}
"""

MAX_RECALL = 5


def parse_selected(raw: str, valid: set[str]) -> list[str]:
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return []
    names = data.get("selected_memories") if isinstance(data, dict) else None
    if not isinstance(names, list):
        return []
    return [name for name in names if isinstance(name, str) and name in valid][:MAX_RECALL]


async def select_memories(
    user_input: str,
    manifest: str,
    valid: Sequence[str] | set[str],
    *,
    settings: Any = None,
) -> list[str]:
    allowed = set(valid)
    api_key = getattr(settings, "api_key", None) or ""
    model = getattr(settings, "model", None) or ""
    base_url = getattr(settings, "base_url", None) or ""
    if not api_key or not model:
        return []
    try:
        from openai import AsyncOpenAI

        client = AsyncOpenAI(api_key=api_key, base_url=base_url or None)
        response = await client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": SELECT_SYSTEM},
                {
                    "role": "user",
                    "content": f"最新输入：{user_input}\n\n记忆清单：\n{manifest}",
                },
            ],
            temperature=0,
            response_format={"type": "json_object"},
        )
        content = response.choices[0].message.content or ""
        return parse_selected(content, allowed)
    except Exception:
        return []
