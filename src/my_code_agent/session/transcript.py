"""会话 jsonl：落在 CODE_AGENT_HOME 下按 cwd 转码隔离的项目目录。"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic_ai.messages import ModelMessagesTypeAdapter
from pydantic_core import to_jsonable_python


class SessionStore:
    """append / rewrite / load。压缩存档放 compact-history/，不出现在 /resume。"""

    def __init__(self, project_dir: Path) -> None:
        self.project_dir = Path(project_dir)

    def session_file(self, session_id: str) -> Path:
        return self.project_dir / f"{session_id}.jsonl"

    def append(self, session_id: str, messages: list[Any]) -> None:
        if not messages:
            return
        path = self.session_file(session_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            for msg in messages:
                fh.write(json.dumps(to_jsonable_python(msg), ensure_ascii=False) + "\n")

    def rewrite(self, session_id: str, messages: list[Any]) -> None:
        path = self.session_file(session_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            for msg in messages:
                fh.write(json.dumps(to_jsonable_python(msg), ensure_ascii=False) + "\n")

    def archive(self, session_id: str) -> Path:
        src = self.session_file(session_id)
        archive_dir = self.project_dir / "compact-history"
        archive_dir.mkdir(parents=True, exist_ok=True)
        dest = archive_dir / f"{session_id}-{datetime.now():%Y%m%d-%H%M%S}.jsonl"
        if src.is_file():
            dest.write_bytes(src.read_bytes())
        else:
            dest.write_text("", encoding="utf-8")
        return dest

    def load(self, session_id: str) -> list[Any]:
        """整份 JSON 数组交给 TypeAdapter，不要先 json.loads 再拼对象（会丢掉 Binary）。"""
        path = self.session_file(session_id)
        if not path.is_file():
            return []
        lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        if not lines:
            return []
        return ModelMessagesTypeAdapter.validate_json("[" + ",".join(lines) + "]")

    def list_sessions(self) -> list[tuple[str, datetime, str]]:
        if not self.project_dir.is_dir():
            return []
        files = sorted(
            self.project_dir.glob("*.jsonl"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        return [
            (path.stem, datetime.fromtimestamp(path.stat().st_mtime), first_prompt(path))
            for path in files
        ]


def first_prompt(path: Path) -> str:
    """跳过召回 / 通知，取第一条真正的用户输入当列表摘要。"""
    try:
        with open(path, encoding="utf-8") as fh:
            for _ in range(20):
                line = fh.readline()
                if not line:
                    break
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    continue
                for part in msg.get("parts", []) if isinstance(msg, dict) else []:
                    if part.get("part_kind") != "user-prompt":
                        continue
                    content = str(part.get("content", ""))
                    if content.startswith(
                        ("<system-reminder>", "<task-notification>", "<monitor-event>")
                    ):
                        continue
                    return content
    except OSError:
        return "(无法读取)"
    return "(空会话)"
