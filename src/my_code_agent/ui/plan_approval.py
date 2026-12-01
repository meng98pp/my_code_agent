"""L3e 用 stdin 审批计划。完整 picker 留到 L6。"""

from __future__ import annotations

import asyncio
from pathlib import Path

from my_code_agent.interfaces.ask import PlanChoice


class StdinPlanApproval:
    async def prompt(self, plan: str, plan_file: Path) -> tuple[PlanChoice, str]:
        body = (
            f"计划文件：{plan_file}\n"
            f"{plan}\n"
            "1. 批准，开始实现\n"
            "2. 不批准，继续完善（可再输入意见）\n"
            "3. 拒绝\n"
            "请输入 1 / 2 / 3（直接回车视为拒绝）："
        )
        try:
            raw = await asyncio.to_thread(input, body)
        except EOFError:
            return "deny", ""
        text = (raw or "").strip().lower()
        if text in ("1", "approve", "y", "yes"):
            return "approve", ""
        if text in ("2", "keep"):
            try:
                feedback = await asyncio.to_thread(input, "告诉模型要改什么（直接回车跳过）：")
            except EOFError:
                feedback = ""
            return "keep", (feedback or "").strip()
        return "deny", ""
