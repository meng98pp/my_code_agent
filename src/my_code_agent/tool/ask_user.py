"""ask_user_question：歧义先问。TUI picker 留到 L6，本层走 AskUserPort。"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field
from pydantic_ai import RunContext
from pydantic_ai.exceptions import ModelRetry

from my_code_agent.interfaces.ask import Question, QuestionOption
from my_code_agent.interfaces.tools import ToolSpec

from .registry import ToolRegistry


class QuestionOptionIn(BaseModel):
    label: str
    description: str = ""


class QuestionIn(BaseModel):
    question: str
    header: str
    options: list[QuestionOptionIn] = Field(min_length=2, max_length=4)
    multi_select: bool = False


def _to_questions(raw: list[QuestionIn]) -> list[Question]:
    return [
        Question(
            question=item.question,
            header=item.header,
            options=[QuestionOption(label=o.label, description=o.description) for o in item.options],
            multi_select=item.multi_select,
        )
        for item in raw
    ]


async def ask_user_question(ctx: RunContext[Any], questions: list[QuestionIn]) -> str:
    """执行中向用户提 1–4 道多选题。需求有歧义、多种实现要选、或拿不准方向时用。

    每题 2–4 个选项。用户还可以选「其他」自己输入。

    Args:
        questions: 1–4 道题，每题含 question、header、options
    """
    if not (1 <= len(questions) <= 4):
        raise ModelRetry("一次提 1-4 个问题")
    port = getattr(ctx.deps, "ask_user", None)
    if port is None:
        return "当前没有提问入口，未获得用户回答。请停下来等用户指示。"
    answers = await port.ask(_to_questions(questions))
    if answers is None:
        return "用户取消了提问，未提供任何回答。请等待用户进一步指示，不要自作主张。"
    formatted = "; ".join(f'"{q}" → "{a}"' for q, a in answers.items())
    return f"用户回答如下：{formatted}。请基于这些回答继续。"


def register(registry: ToolRegistry) -> None:
    registry.add(
        ToolSpec(
            name="ask_user_question",
            handler=ask_user_question,
            readonly=True,
            description="向用户提多选题以澄清需求。",
        )
    )
