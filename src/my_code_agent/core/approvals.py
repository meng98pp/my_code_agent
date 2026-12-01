"""子 Agent 审批排队：后台不能直接 stdin，冒泡到主循环再问。"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from my_code_agent.interfaces.permissions import ApprovalChoice


@dataclass
class PendingApproval:
    """子 Agent 挂起等待的一次人工选择；future 由主循环 set_result。"""

    job: Any
    tool_name: str
    args: dict[str, Any]
    future: asyncio.Future


class ApprovalQueue:
    def __init__(self) -> None:
        self._pending: list[PendingApproval] = []

    async def request(self, job: Any, tool_name: str, args: Mapping[str, Any]) -> ApprovalChoice:
        """子 Agent 调用：入队后挂起，直到主循环 flush。"""
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending.append(PendingApproval(job, tool_name, dict(args), fut))
        return await fut

    def pop(self) -> PendingApproval | None:
        """取出下一条仍有效的请求；对应 job 已停则自动 deny。"""
        while self._pending:
            req = self._pending.pop(0)
            job = req.job
            if getattr(job, "status", None) == "running" and not req.future.done():
                return req
            if not req.future.done():
                req.future.set_result("deny")
        return None


class BoundSubApproval:
    """绑在某个 sub job 上的 ApprovalPort。"""

    def __init__(self, queue: ApprovalQueue, job: Any) -> None:
        self._queue = queue
        self._job = job

    async def prompt(self, tool_name: str, args: Mapping[str, Any]) -> ApprovalChoice:
        return await self._queue.request(self._job, tool_name, args)
