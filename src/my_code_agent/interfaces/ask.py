"""向用户提问与审批计划。实现放在 ui，tool 只调端口。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Protocol

PlanChoice = Literal["approve", "keep", "deny"]


@dataclass
class QuestionOption:
    label: str
    description: str = ""


@dataclass
class Question:
    question: str
    header: str
    options: list[QuestionOption] = field(default_factory=list)
    multi_select: bool = False


class AskUserPort(Protocol):
    async def ask(self, questions: Sequence[Question]) -> dict[str, str] | None:
        """返回答案 {问句: 选择}；取消返回 None。"""
        ...


class PlanApprovalPort(Protocol):
    async def prompt(self, plan: str, plan_file: Path) -> tuple[PlanChoice, str]:
        """返回 (approve|keep|deny, 反馈)。keep 的反馈是修改意见。"""
        ...
