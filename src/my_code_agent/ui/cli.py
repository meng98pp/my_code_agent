"""L2 最小 REPL：标准输入。完整 prompt_toolkit 键位留到 L6。"""

from __future__ import annotations

import asyncio
import logging
import sys

from my_code_agent.config import ConfigError, load_settings, require_api_key, resolve_paths
from my_code_agent.core import App

from .approval import StdinApproval
from .ask import StdinAskUser
from .plan_approval import StdinPlanApproval
from .sink import ConsoleSink


def main() -> None:
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    try:
        settings = load_settings()
        require_api_key(settings)
        paths = resolve_paths(settings)
    except ConfigError as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(2) from exc

    print(f"my_code_agent L3e  {settings.model}")
    opts = settings.model_request_options()
    if opts:
        bits = "  ".join(f"{k}={v}" for k, v in opts.items())
        print(f"模型参数：{bits}")
    print(f"数据根：{paths.home}")
    print(f"记忆目录（本层不创建）：{paths.memory_dir()}")
    print("权限：/mode 切换（Shift+Tab 留到 L6）")
    print("输入 /help 查看命令，/exit 退出。\n")
    try:
        asyncio.run(_loop(settings, paths))
    except KeyboardInterrupt:
        print()


async def _loop(settings, paths) -> None:
    app = App(
        settings,
        paths,
        sink=ConsoleSink(),
        approval=StdinApproval(),
        ask_user=StdinAskUser(),
        plan_approval=StdinPlanApproval(),
    )
    try:
        while True:
            try:
                panel = app.task_panel_text()
                if panel:
                    print(panel)
                line = input("❯ ")
            except EOFError:
                print()
                return
            action = await app.handle_line(line)
            if action == "exit":
                return
    finally:
        app.close()
