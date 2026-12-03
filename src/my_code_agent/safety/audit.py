"""工具调用审计：append-only JSONL，落在项目目录 audit/ 下。"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_BULKY = {"content", "old_string", "new_string"}


def audit_path(project_dir: Path, session_id: str) -> Path:
    return Path(project_dir) / "audit" / f"{session_id}.jsonl"


def digest_args(args: dict | None) -> str:
    slim = slim_args(args or {})
    blob = json.dumps(slim, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def slim_args(args: dict) -> dict:
    slim: dict[str, Any] = {}
    for key, value in args.items():
        text = str(value)
        if key in _BULKY or len(text) > 200:
            slim[key] = text[:80] + f"...({len(text)} chars)"
        else:
            slim[key] = text
    return slim


def append(
    project_dir: Path | None,
    session_id: str,
    *,
    actor: str,
    tool: str,
    args: dict | None,
    mode: str,
    rule: str | None,
    classifier: dict | None,
    human: str | None,
    executed: bool,
    op_id: str | None = None,
    cwd: str | None = None,
) -> None:
    if not session_id or project_dir is None:
        return
    record: dict[str, Any] = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "session_id": session_id,
        "actor": actor,
        "tool": tool,
        "args_digest": digest_args(args),
        "args": slim_args(args or {}),
        "mode": mode,
        "rule": rule,
        "classifier": classifier,
        "human": human,
        "executed": executed,
        "op_id": op_id,
    }
    if cwd is not None:
        record["cwd"] = cwd
    path = audit_path(project_dir, session_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")


def read_recent(project_dir: Path, session_id: str, limit: int = 20) -> list[dict]:
    path = audit_path(project_dir, session_id)
    if not path.is_file():
        return []
    rows: list[dict] = []
    for line in path.read_text(encoding="utf-8").splitlines()[-limit:]:
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return rows


def format_recent(rows: list[dict]) -> str:
    if not rows:
        return "本会话还没有审计记录。"
    lines = []
    for row in rows:
        executed = "执行" if row.get("executed") else "未执行"
        lines.append(
            f"{row.get('ts', '')}  {row.get('actor')}  {row.get('tool')}  "
            f"{executed}  {row.get('rule')}  {row.get('mode')}"
        )
    return "\n".join(lines)
