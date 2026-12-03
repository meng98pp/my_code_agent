"""dream 闸门与 fork 写闸。无 SDK。"""

from __future__ import annotations

import time
from pathlib import Path

DREAM_MIN_HOURS = 24
DREAM_MIN_SESSIONS = 5
MAX_FORK_REQUESTS = 10
LOCK_NAME = ".consolidate-lock"
MARKERS_DIR = "session-markers"


def lock_path(memory_dir: Path) -> Path:
    return Path(memory_dir) / LOCK_NAME


def marker_dir(project_dir: Path) -> Path:
    """L5 有 jsonl 之前，用空文件记录会话，供 dream 数「至少 5 个会话」。"""
    return Path(project_dir) / MARKERS_DIR


def touch_session_marker(project_dir: Path, session_id: str) -> None:
    folder = marker_dir(project_dir)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / session_id).touch()


def dream_due(memory_dir: Path, project_dir: Path, session_id: str) -> bool:
    lock = lock_path(memory_dir)
    last = lock.stat().st_mtime if lock.is_file() else 0.0
    if time.time() - last < DREAM_MIN_HOURS * 3600:
        return False
    ids: set[str] = set()
    folder = marker_dir(project_dir)
    if folder.is_dir():
        for path in folder.iterdir():
            if path.is_file() and path.name != session_id and path.stat().st_mtime > last:
                ids.add(path.name)
    try:
        for path in Path(project_dir).glob("*.jsonl"):
            if path.stem != session_id and path.stat().st_mtime > last:
                ids.add(path.stem)
    except OSError:
        pass
    return len(ids) >= DREAM_MIN_SESSIONS


def extract_prompt(manifest: str) -> str:
    extra = ""
    if manifest:
        extra = (
            "\n## 现有记忆文件\n\n"
            f"{manifest}\n\n"
            "写之前先对照清单，优先更新已有文件。\n"
        )
    return (
        "你是记忆提取子代理。只根据上面的对话更新持久记忆，不要读源码、不要跑命令。\n"
        "回合有限：先并行 read_file 可能要改的文件，再并行写入。\n"
        "没有值得保存的内容就回复「无需保存」。\n"
        f"{extra}"
    )


def dream_prompt(memory_dir: Path, manifest: str) -> str:
    return (
        f"# Dream：整理记忆\n\n目录：{memory_dir}（已存在，不要 mkdir）\n\n"
        "读 MEMORY.md 和下面清单，合并重复、修正过期、相对日期改成绝对日期。"
        "被合并的旧文件用 write_file 写成空文件。最后把 MEMORY.md 收成每条一行、150 字内的索引，"
        "不要把正文写进索引。\n\n"
        f"现有记忆：\n{manifest or '（无）'}\n"
    )


def fork_denial(tool_name: str) -> str:
    return f"后台记忆 agent 只允许写记忆目录内的文件，这次 {tool_name} 调用被拒绝。"


async def apply_fork_tool(
    tool_name: str,
    args: dict,
    handler,
    memory_root: Path,
):
    """读一律放行；写只允许记忆根内。没有审批可回退。"""
    from my_code_agent.safety.path_policy import is_memory_path

    if tool_name == "read_file":
        return await handler(args)
    path = str(args.get("path", ""))
    if tool_name in ("write_file", "edit_file") and is_memory_path(path, memory_root):
        return await handler(args)
    return fork_denial(tool_name)
