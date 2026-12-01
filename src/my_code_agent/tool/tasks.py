"""task_create / task_list / task_get / task_update。落盘由 TasksStore 完成。"""

from __future__ import annotations

from dataclasses import asdict
from typing import Any, Literal

from pydantic_ai import RunContext
from pydantic_ai.exceptions import ModelRetry

from my_code_agent.interfaces.tools import ToolSpec

from .registry import ToolRegistry

TaskUpdateStatus = Literal["pending", "in_progress", "completed", "deleted"]
_SUMMARY_FIELDS = ("id", "subject", "status", "blocked_by")


def _store(ctx: RunContext[Any]) -> Any:
    store = ctx.deps.tasks_store
    if store is None:
        raise ModelRetry("当前会话没有任务存储")
    return store


def task_create(
    ctx: RunContext[Any],
    subject: str,
    description: str,
    active_form: str | None = None,
) -> dict[str, str]:
    """把多步工作拆成一条待办。只有一步的小事不要建。

    新建默认 pending。开工前改成 in_progress，做完立刻 completed。

    Args:
        subject: 简短祈使句标题
        description: 这条到底要做什么
        active_form: 进行中时展示的短语；不传就用 subject
    """
    task_id = _store(ctx).create(subject=subject, description=description, active_form=active_form)
    return {"id": task_id, "subject": subject}


def task_list(ctx: RunContext[Any]) -> list[dict[str, Any]]:
    """列出所有 task 的摘要。做完一条后看下一条做哪个。优先按 id 从小到大。"""
    return [{k: asdict(t)[k] for k in _SUMMARY_FIELDS} for t in _store(ctx).list()]


def task_get(ctx: RunContext[Any], task_id: str) -> dict[str, Any]:
    """取回单条完整内容。开始做之前调一次。

    Args:
        task_id: 要查询的 task id
    """
    task = _store(ctx).get(task_id)
    if task is None:
        raise ModelRetry(f"task #{task_id} 不存在，可以先 task_list 看看现在有哪些 task")
    return asdict(task)


def task_update(
    ctx: RunContext[Any],
    task_id: str,
    status: TaskUpdateStatus | None = None,
    subject: str | None = None,
    description: str | None = None,
    active_form: str | None = None,
    add_blocks: list[str] | None = None,
    add_blocked_by: list[str] | None = None,
) -> dict[str, Any]:
    """更新已有 task。开工切 in_progress，做完切 completed。没做完不要标完成。

    status=deleted 会删掉这条，不会留下 deleted 记录。

    Args:
        task_id: 要更新的 id
        status: pending / in_progress / completed / deleted
        subject: 新标题
        description: 新描述
        active_form: 新的进行时短语
        add_blocks: 追加：哪些 task 被本条挡住
        add_blocked_by: 追加：本条要等哪些 task
    """
    store = _store(ctx)
    task = store.get(task_id)
    if task is None:
        raise ModelRetry(f"task #{task_id} 不存在，可以先 task_list 看看现在有哪些 task")
    if status == "deleted":
        store.delete(task_id)
        return {"success": True, "task_id": task_id, "deleted": True}
    candidates = {
        "status": status,
        "subject": subject,
        "description": description,
        "active_form": active_form,
        "add_blocks": add_blocks,
        "add_blocked_by": add_blocked_by,
    }
    fields = {k: v for k, v in candidates.items() if v is not None}
    if not fields:
        raise ModelRetry(
            "task_update 没传任何要改的字段，至少要传 status / subject / description / "
            "active_form / add_blocks / add_blocked_by 中的一个"
        )
    updated = store.update(task_id, **fields)
    return {
        "success": True,
        "task_id": task_id,
        "updated_fields": list(fields.keys()),
        "task": asdict(updated),
    }


def register(registry: ToolRegistry) -> None:
    registry.add(
        ToolSpec(
            name="task_create",
            handler=task_create,
            readonly=True,
            description="新建一条会话待办。",
        )
    )
    registry.add(
        ToolSpec(
            name="task_list",
            handler=task_list,
            readonly=True,
            description="列出待办摘要。",
        )
    )
    registry.add(
        ToolSpec(
            name="task_get",
            handler=task_get,
            readonly=True,
            description="读取一条待办的完整内容。",
        )
    )
    registry.add(
        ToolSpec(
            name="task_update",
            handler=task_update,
            readonly=True,
            sequential=True,
            description="更新或删除一条待办。",
        )
    )
