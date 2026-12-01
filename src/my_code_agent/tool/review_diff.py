"""采集待审阅 diff：优先 git，否则 FileHistory 本轮改动。"""

from __future__ import annotations

import difflib
import os
import re
import subprocess
from pathlib import Path

DIFF_MAX_CHARS = 80_000


def collect_diff(
    base_ref: str = "HEAD",
    paths: list[str] | None = None,
    file_history: object | None = None,
) -> tuple[str, list[str]]:
    """(diff 文本, 改动路径)。无 git 输出时退回本会话 FileHistory。"""
    git_text, git_paths = _git_diff(base_ref, paths)
    if git_text.strip():
        return _clip(git_text), git_paths
    hist_text, hist_paths = _history_diff(file_history, paths)
    return _clip(hist_text), hist_paths


def write_diff_file(session_id: str, diff: str, *, folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{session_id or 'session'}-latest.diff"
    path.write_text(diff, encoding="utf-8")
    return path


def _clip(text: str) -> str:
    if len(text) <= DIFF_MAX_CHARS:
        return text
    return text[:DIFF_MAX_CHARS] + "\n\n…(diff 已截断)"


def _git_diff(base_ref: str, paths: list[str] | None) -> tuple[str, list[str]]:
    cmd = ["git", "diff", "--no-color", base_ref or "HEAD"]
    if paths:
        cmd += ["--", *[os.path.abspath(p) for p in paths]]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=20,
            cwd=os.getcwd(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return "", []
    if proc.returncode != 0:
        return "", []
    text = proc.stdout or ""
    return text, _paths_from_diff(text)


def _paths_from_diff(text: str) -> list[str]:
    found = []
    for match in re.finditer(r"^\+\+\+\s+b/(.+)$", text, re.M):
        found.append(match.group(1).strip())
    return list(dict.fromkeys(found))


def _history_diff(file_history: object | None, paths: list[str] | None) -> tuple[str, list[str]]:
    ops = [
        op
        for op in getattr(file_history, "operations", []) or []
        if getattr(op, "status", "") == "committed"
    ]
    if not ops:
        return "", []
    wanted = {os.path.abspath(p) for p in (paths or [])} if paths else None
    chunks: list[str] = []
    used: list[str] = []
    for op in ops[-8:]:
        path = getattr(op, "path", "")
        if wanted and os.path.abspath(path) not in wanted:
            continue
        current = _read(path)
        before = _read_backup(file_history, op)
        chunks.append(_unified(path, before, current))
        used.append(path)
    return "\n".join(chunks), used


def _read(path: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8")
    except OSError:
        return ""


def _read_backup(file_history: object, op: object) -> str:
    backup_name = getattr(op, "backup_name", None)
    if not backup_name:
        return ""
    folder = getattr(file_history, "dir", None)
    if folder is None:
        return ""
    try:
        return (Path(folder) / backup_name).read_text(encoding="utf-8")
    except OSError:
        return ""


def _unified(path: str, before: str, after: str) -> str:
    return "".join(
        difflib.unified_diff(
            before.splitlines(True),
            after.splitlines(True),
            fromfile=f"a/{path}",
            tofile=f"b/{path}",
        )
    )
