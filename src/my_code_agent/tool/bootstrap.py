"""显式装配内置工具。core 只调用这里，不散落 import 各工具模块。"""

from __future__ import annotations

from . import agents as agent_tools
from . import ask_user as ask_user_tools
from . import file as file_tools
from . import monitor as monitor_tools
from . import plan as plan_tools
from . import review as review_tools
from . import shell as shell_tools
from . import skills as skill_tools
from . import tasks as task_tools
from .registry import ToolRegistry


def bootstrap_tools() -> ToolRegistry:
    """注册顺序即主 Agent 工具表；子 Agent 另有自己的白名单。"""
    registry = ToolRegistry()
    file_tools.register(registry)
    skill_tools.register(registry)
    shell_tools.register(registry)
    monitor_tools.register(registry)
    task_tools.register(registry)
    ask_user_tools.register(registry)
    plan_tools.register(registry)
    agent_tools.register(registry)
    review_tools.register(registry)
    return registry
