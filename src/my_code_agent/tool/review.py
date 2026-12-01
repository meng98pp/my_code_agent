"""review_code：采 diff，派只读 review 子 Agent。"""

from __future__ import annotations

import json
from typing import Any

from pydantic_ai import RunContext

from my_code_agent.agent.subagent import run_subagent
from my_code_agent.interfaces.tasking import REQUEST_LIMITS, TaskSpec
from my_code_agent.interfaces.tools import ToolSpec

from .registry import ToolRegistry
from .review_diff import collect_diff, write_diff_file
from .shell import _background_notice


async def review_code(
    ctx: RunContext[Any],
    base_ref: str = "HEAD",
    paths: list[str] | None = None,
) -> str:
    """审查当前工作区相对 base_ref 的改动（默认 git diff HEAD）。只读，不写项目文件。

    Args:
        base_ref: git 对比基准，默认 HEAD
        paths: 只审查这些路径；不传则审查全部改动
    """
    job = await spawn_review_job(ctx.deps, base_ref=base_ref, paths=paths)
    if job is None:
        return json.dumps(
            {"summary": "没有可审查的改动", "findings": [], "test_gaps": []},
            ensure_ascii=False,
        )
    return _background_notice(
        job,
        f"代码审阅已在后台开始，job id: {job.id}，完成通知的 <result> 是 JSON（summary/findings/test_gaps）",
    )


async def spawn_review_job(
    deps: Any,
    base_ref: str = "HEAD",
    paths: list[str] | None = None,
    description: str = "code-review",
) -> Any:
    """无改动或没有 review 类型时返回 None；diff 落在数据根 reviews/。"""
    catalog = getattr(deps, "catalog", None)
    atype = catalog.get("review") if catalog is not None else None
    if atype is None or deps.job_registry is None:
        return None
    diff, changed = collect_diff(base_ref, paths, deps.file_history)
    if not diff.strip():
        return None
    home = getattr(deps.job_registry, "root", None)
    folder = (home / "reviews") if home is not None else deps.file_history.dir
    diff_path = write_diff_file(deps.session_id, diff, folder=folder)
    spec = TaskSpec(
        goal="审查当前代码改动中的正确性、回归风险和测试缺口",
        agent_type="review",
        question="只报告可执行的问题，每条指出文件、失败方式和最小修复",
        focus_paths=[str(diff_path), *changed[:7]],
        constraints=["只读", "不要修改任何文件", "不要执行有副作用的命令"],
        parent_summary=f"diff 已写入 {diff_path}，先 read_file 读它再看焦点路径。",
        max_requests=REQUEST_LIMITS["review"],
    ).normalized()
    return await deps.job_registry.spawn_agent(
        description,
        lambda job: run_subagent(atype, spec, job, deps),
    )


def register(registry: ToolRegistry) -> None:
    registry.add(
        ToolSpec(
            name="review_code",
            handler=review_code,
            readonly=True,
            description="审查工作区改动，后台返回 JSON findings。",
        )
    )
