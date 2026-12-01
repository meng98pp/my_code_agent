"""会话待办：每个 task 一个 JSON，落在 {CODE_AGENT_HOME}/tasks/<session_id>/。"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Literal

TaskStatus = Literal["pending", "in_progress", "completed"]

_HIGHWATERMARK = ".highwatermark"
_STATUS_MARK = {
    "completed": "✔",
    "in_progress": "▶",
    "pending": "☐",
}


@dataclass
class Task:
    id: str
    subject: str
    description: str
    active_form: str | None = None
    status: TaskStatus = "pending"
    blocks: list[str] = field(default_factory=list)
    blocked_by: list[str] = field(default_factory=list)


class TasksStore:
    """内存 + 每条 JSON。id 单调递增，删除不复用（highwatermark）。"""

    def __init__(self, session_id: str, *, root: Path) -> None:
        self.session_id = session_id
        self.dir = Path(root)
        self.dir.mkdir(parents=True, exist_ok=True)
        self._tasks: dict[str, Task] = {}
        for path in self._json_paths():
            try:
                task = Task(**json.loads(path.read_text(encoding="utf-8")))
            except (OSError, json.JSONDecodeError, TypeError):
                continue
            self._tasks[task.id] = task
        self._highwatermark = self._read_highwatermark()

    def create(self, subject: str, description: str, active_form: str | None = None) -> str:
        current_max = max((int(tid) for tid in self._tasks), default=0)
        next_id = max(current_max, self._highwatermark) + 1
        task = Task(
            id=str(next_id),
            subject=subject,
            description=description,
            active_form=active_form,
        )
        self._tasks[task.id] = task
        self._write(task)
        return task.id

    def list(self) -> list[Task]:
        return sorted(self._tasks.values(), key=lambda t: int(t.id))

    def get(self, task_id: str) -> Task | None:
        return self._tasks.get(task_id)

    def update(self, task_id: str, **fields: Any) -> Task:
        task = self._tasks.get(task_id)
        if task is None:
            raise KeyError(f"task #{task_id} not found")
        add_blocks = fields.pop("add_blocks", None)
        add_blocked_by = fields.pop("add_blocked_by", None)
        new_blocks = list(dict.fromkeys(task.blocks + list(add_blocks))) if add_blocks else task.blocks
        new_blocked_by = (
            list(dict.fromkeys(task.blocked_by + list(add_blocked_by))) if add_blocked_by else task.blocked_by
        )
        updated = replace(task, **fields, blocks=new_blocks, blocked_by=new_blocked_by)
        self._tasks[task_id] = updated
        self._write(updated)
        return updated

    def delete(self, task_id: str) -> None:
        if task_id not in self._tasks:
            raise KeyError(f"task #{task_id} not found")
        current_max = max((int(tid) for tid in self._tasks), default=0)
        if current_max > self._highwatermark:
            self._highwatermark = current_max
            self._write_highwatermark(self._highwatermark)
        del self._tasks[task_id]
        self._task_path(task_id).unlink(missing_ok=True)

    def format_panel(self) -> str:
        tasks = self.list()
        if not tasks:
            return ""
        return "\n".join(f"  {_STATUS_MARK.get(t.status, '?')} {t.subject}" for t in tasks)

    def _json_paths(self) -> Iterator[Path]:
        if not self.dir.exists():
            return
        for path in self.dir.iterdir():
            if path.suffix == ".json" and not path.name.startswith("."):
                yield path

    def _task_path(self, task_id: str) -> Path:
        return self.dir / f"{task_id}.json"

    def _highwatermark_path(self) -> Path:
        return self.dir / _HIGHWATERMARK

    def _read_highwatermark(self) -> int:
        path = self._highwatermark_path()
        if not path.exists():
            return 0
        try:
            return int(path.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            return 0

    def _write_highwatermark(self, value: int) -> None:
        self._highwatermark_path().write_text(str(value), encoding="utf-8")

    def _write(self, task: Task) -> None:
        self._task_path(task.id).write_text(
            json.dumps(asdict(task), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
