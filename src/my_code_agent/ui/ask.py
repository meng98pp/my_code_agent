"""L3e 用 stdin 收集多选题。完整 picker 留到 L6。"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence

from my_code_agent.interfaces.ask import Question


class StdinAskUser:
    async def ask(self, questions: Sequence[Question]) -> dict[str, str] | None:
        answers: dict[str, str] = {}
        for index, question in enumerate(questions, start=1):
            text = self._render(index, len(questions), question)
            try:
                raw = await asyncio.to_thread(input, text)
            except EOFError:
                return None
            line = (raw or "").strip()
            if line.lower() in ("q", "quit", "cancel", "取消"):
                return None
            parsed = self._parse(question, line)
            if parsed is None:
                return None
            answers[question.question] = parsed
        return answers

    def _render(self, index: int, total: int, question: Question) -> str:
        lines = [f"[{index}/{total}] {question.header}：{question.question}"]
        for i, option in enumerate(question.options, start=1):
            extra = f" — {option.description}" if option.description else ""
            lines.append(f"  {i}. {option.label}{extra}")
        other = len(question.options) + 1
        lines.append(f"  {other}. 其他（输入「{other}:你的话」）")
        if question.multi_select:
            lines.append("多选请用逗号分隔编号，直接回车取消：")
        else:
            lines.append("请输入编号，直接回车取消：")
        return "\n".join(lines)

    def _parse(self, question: Question, line: str) -> str | None:
        if not line:
            return None
        other_n = str(len(question.options) + 1)
        if ":" in line and line.split(":", 1)[0].strip() in (other_n, "其他"):
            custom = line.split(":", 1)[1].strip()
            return custom or "[空]"
        tokens = [part.strip() for part in line.replace("，", ",").split(",") if part.strip()]
        labels: list[str] = []
        for token in tokens:
            if not token.isdigit():
                return line
            n = int(token)
            if 1 <= n <= len(question.options):
                labels.append(question.options[n - 1].label)
            elif n == len(question.options) + 1:
                labels.append("其他")
        if not labels:
            return None
        if not question.multi_select:
            return labels[0]
        return ", ".join(labels)
