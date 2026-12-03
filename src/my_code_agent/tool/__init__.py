"""工具实现与注册表、Skill 加载、MCP。

不 import agent 单例；通过 ToolContext 协议取会话状态。
"""

from .agents import run_agent
from .ask_user import ask_user_question
from .bootstrap import bootstrap_tools
from .file import edit_file, read_and_register, read_file, write_file
from .file_state import ReadFileState
from .mcp import McpRegistry
from .monitor import monitor
from .plan import enter_plan_mode, exit_plan_mode
from .registry import ToolRegistry
from .review import review_code
from .shell import job_kill, run_command
from .skills import SkillCatalog, discover_skills, load_skill
from .tasks import task_create, task_get, task_list, task_update

__all__ = [
    "McpRegistry",
    "ReadFileState",
    "SkillCatalog",
    "ToolRegistry",
    "ask_user_question",
    "bootstrap_tools",
    "discover_skills",
    "edit_file",
    "enter_plan_mode",
    "exit_plan_mode",
    "job_kill",
    "load_skill",
    "monitor",
    "read_and_register",
    "read_file",
    "review_code",
    "run_agent",
    "run_command",
    "task_create",
    "task_get",
    "task_list",
    "task_update",
    "write_file",
]
