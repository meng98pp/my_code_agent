"""调用级写文件备份（/undo）+ 对话检查点（/rewind）。"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import shutil
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path


@dataclass
class Checkpoint:
    history_index: int
    prompt: str
    timestamp: float
    backups: dict = field(default_factory=dict)


@dataclass
class FileOperation:
    op_id: str
    tool: str
    path: str
    ts: float
    mode: str
    decision_source: str
    before_hash: str | None
    after_hash: str | None
    backup_name: str | None
    created: bool
    status: str


@dataclass
class FileChange:
    path: str
    action: str
    insertions: int
    deletions: int


def _count_diff(current, target) -> tuple[int, int]:
    cur = (current or b"").decode("utf-8", "replace").splitlines()
    tgt = (target or b"").decode("utf-8", "replace").splitlines()
    insertions = deletions = 0
    matcher = difflib.SequenceMatcher(None, cur, tgt, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag in ("replace", "delete"):
            deletions += i2 - i1
        if tag in ("replace", "insert"):
            insertions += j2 - j1
    return insertions, deletions


class FileHistory:
    """版本备份在 file-history/<session_id>/；检查点元数据在 checkpoints.json。"""

    def __init__(self, session_id: str, root: Path) -> None:
        self.session_id = session_id
        self.dir = Path(root) / "file-history" / session_id
        self.checkpoints: list[Checkpoint] = []
        self.versions: dict[str, list] = {}
        self.operations: list[FileOperation] = []
        self._load()

    def begin_op(
        self,
        path: str,
        tool: str,
        mode: str = "",
        decision_source: str = "",
    ) -> FileOperation:
        path = os.path.abspath(path)
        self.track_edit(path)
        existed = os.path.exists(path)
        digest = self._hash_file(path) if existed else None
        op_id = uuid.uuid4().hex[:12]
        backup_name = None
        if existed:
            backup_name = f"op-{op_id}"
            self.dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, self.dir / backup_name)
        op = FileOperation(
            op_id=op_id,
            tool=tool,
            path=path,
            ts=time.time(),
            mode=mode,
            decision_source=decision_source,
            before_hash=digest,
            after_hash=None,
            backup_name=backup_name,
            created=not existed,
            status="prepared",
        )
        self.operations.append(op)
        self._save()
        return op

    def commit_op(self, op: FileOperation) -> None:
        op.after_hash = self._hash_file(op.path)
        op.status = "committed"
        self._save()

    def rollback_op(self, op: FileOperation) -> None:
        if op.status == "rolled_back":
            return
        if op.created or op.backup_name is None:
            if os.path.exists(op.path):
                os.remove(op.path)
        else:
            shutil.copy2(self.dir / op.backup_name, op.path)
        op.status = "rolled_back"
        self._save()

    def rollback_last_op(self) -> FileOperation | None:
        for op in reversed(self.operations):
            if op.status in ("committed", "prepared"):
                self.rollback_op(op)
                return op
        return None

    def _hash_file(self, path: str) -> str | None:
        try:
            return hashlib.sha256(Path(path).read_bytes()).hexdigest()
        except OSError:
            return None

    def track_edit(self, path: str) -> None:
        path = os.path.abspath(path)
        if path in self.versions:
            return
        self.versions[path] = [self._backup(path, 1)]
        self._save()

    def make_checkpoint(self, history_index: int, prompt: str) -> None:
        backups = {}
        for path, names in self.versions.items():
            latest = len(names)
            if self._current(path) != self._read_version(path, latest):
                names.append(self._backup(path, latest + 1))
            backups[path] = len(names)
        self.checkpoints.append(Checkpoint(history_index, prompt, time.time(), backups))
        self._save()

    def diff_stats(self, cp: Checkpoint) -> list[FileChange]:
        plan: list[FileChange] = []
        for path in self.versions:
            target = self._content_at(cp, path)
            current = self._current(path)
            if target == current:
                continue
            action = "delete" if target is None else "restore"
            insertions, deletions = _count_diff(current, target)
            plan.append(FileChange(path, action, insertions, deletions))
        return plan

    def turn_stats(self, cp: Checkpoint) -> list[FileChange]:
        index = self.checkpoints.index(cp)
        nxt = self.checkpoints[index + 1] if index + 1 < len(self.checkpoints) else None
        changes: list[FileChange] = []
        for path in self.versions:
            before = self._content_at(cp, path)
            after = self._content_at(nxt, path) if nxt else self._current(path)
            if before == after:
                continue
            if before is None:
                action = "create"
            elif after is None:
                action = "delete"
            else:
                action = "edit"
            insertions, deletions = _count_diff(before, after)
            changes.append(FileChange(path, action, insertions, deletions))
        return changes

    def rewind_files(self, cp: Checkpoint) -> list[FileChange]:
        plan = self.diff_stats(cp)
        for change in plan:
            if change.action == "delete":
                os.remove(change.path)
            else:
                version = self._target_version(cp, change.path)
                name = self.versions[change.path][version - 1]
                shutil.copy2(self.dir / name, change.path)
        return plan

    def drop_from(self, cp: Checkpoint) -> None:
        self.checkpoints = self.checkpoints[: self.checkpoints.index(cp)]
        self._save()

    def _target_version(self, cp: Checkpoint, path: str) -> int:
        return cp.backups.get(path, 1)

    def _content_at(self, cp: Checkpoint, path: str):
        return self._read_version(path, self._target_version(cp, path))

    def _backup(self, path: str, version: int):
        if not os.path.exists(path):
            return None
        digest = hashlib.sha256(path.encode()).hexdigest()[:16]
        name = f"{digest}@v{version}"
        self.dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, self.dir / name)
        return name

    def _read_version(self, path: str, version: int):
        name = self.versions[path][version - 1]
        return None if name is None else (self.dir / name).read_bytes()

    def _current(self, path: str):
        try:
            return Path(path).read_bytes()
        except FileNotFoundError:
            return None

    def _save(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        data = {
            "checkpoints": [asdict(s) for s in self.checkpoints],
            "versions": self.versions,
            "operations": [asdict(op) for op in self.operations],
        }
        (self.dir / "checkpoints.json").write_text(
            json.dumps(data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def _load(self) -> None:
        path = self.dir / "checkpoints.json"
        if not path.exists():
            return
        data = json.loads(path.read_text(encoding="utf-8"))
        self.checkpoints = [Checkpoint(**s) for s in data.get("checkpoints", [])]
        self.versions = data.get("versions", {})
        self.operations = [FileOperation(**op) for op in data.get("operations", [])]
