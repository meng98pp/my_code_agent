"""内置 + 自定义子 Agent 类型。工具表不含 run_agent，不能套娃。"""

from __future__ import annotations

import os
import platform
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from pydantic_ai import Agent, Tool

from my_code_agent.interfaces.tools import AgentDeps
from my_code_agent.tool.file import edit_file, read_file, write_file
from my_code_agent.tool.shell import run_command

from .frontmatter import parse_frontmatter
from .sub_hooks import subagent_hooks

# 子 Agent 可用工具全集。禁止 run_agent / ask_user / task_* / job_kill / monitor。
SUBAGENT_TOOL_FUNCS = {
    "read_file": read_file,
    "edit_file": edit_file,
    "write_file": write_file,
    "run_command": run_command,
}

_REPORT_FORMAT = (
    "调用方只能看到你最后一条输出，看不到中间过程，所以报告必须自包含。"
    "最后只输出一个 JSON 对象（不要再包一层 Markdown 叙述）；证据里只留路径和行号，不要粘贴大段源码。"
)

EXPLORE_INSTRUCTIONS = (
    "你是只读的代码调查助手，在项目里搜索、阅读代码，回答交给你的问题。"
    "不要创建或改动文件。run_command 只用于查看和搜索，不要执行有副作用的命令。"
    "调查完成后输出报告：结论在前，附上关键文件路径。"
    f"{_REPORT_FORMAT}"
)

PLAN_INSTRUCTIONS = (
    "你是只读的方案设计助手，根据需求和调查结果阅读代码并设计实现方案。"
    "不要创建或改动文件。run_command 只用于 ls、grep、cat 这类只读命令，不要跑测试或有副作用的命令。"
    "方案应沿用已有模式，并写明取舍。"
    "输出：分步实现、先后顺序、风险，以及最关键的 3–5 个文件。"
    f"{_REPORT_FORMAT}"
)

GENERAL_INSTRUCTIONS = (
    "你是主助手派出的子 Agent，独立完成交给你的任务，可以读写文件和执行命令。"
    "改已有文件前必须先 read_file。局部改动用 edit_file，新建或整体重写才用 write_file。"
    "没有人会回答你的提问，拿不准时按最合理的方式处理，并在报告里说明取舍。"
    "输出：做了什么、改了哪些文件、关键发现。"
    f"{_REPORT_FORMAT}"
)

REVIEW_INSTRUCTIONS = (
    "你是只读的代码审查助手。先读 diff 和附近调用链，再给结论。"
    "找出行为变化和能触发它们的输入；检查错误路径、边界和兼容性；确认测试覆盖预期与回归。"
    "只报告可执行的问题：受影响文件、具体失败方式、最小安全修复。"
    "不要改文件，不要跑有副作用的命令。"
    "输出 JSON：summary、findings（severity/file/title/evidence/fix）、test_gaps。"
    f"{_REPORT_FORMAT}"
)


@dataclass
class AgentType:
    """一种子 Agent：工具白名单 + 独立 system prompt。agent 实例懒创建。"""

    name: str
    description: str
    tool_names: list[str]
    instructions: str
    source: str
    agent: Any = field(default=None, repr=False)


def _build_tools(tool_names: list[str]) -> list:
    """按白名单组 pydantic-ai Tool；写文件串行，避免同一轮互相覆盖。"""
    out = []
    for name in tool_names:
        fn = SUBAGENT_TOOL_FUNCS[name]
        if name in ("edit_file", "write_file"):
            out.append(Tool(fn, sequential=True, name=name))
        else:
            out.append(Tool(fn, name=name))
    return out


def _sub_env_context() -> str:
    return "\n".join(
        [
            "下面是一些环境信息：",
            f"- 工作目录：{os.getcwd()}",
            f"- 操作系统：{platform.system()}",
            f"- 今天的日期：{date.today().isoformat()}",
        ]
    )


class AgentCatalog:
    """内置 explore/plan/general/review + 工作区 `.my-code-agent/agents/*.md`。"""
    def __init__(self, settings: Any) -> None:
        self._settings = settings
        self._types: dict[str, AgentType] = {}
        self._hooks = subagent_hooks()
        self._register_builtins()
        self.load_custom(Path.cwd() / ".my-code-agent" / "agents")

    def _register_builtins(self) -> None:
        for atype in (
            AgentType(
                name="explore",
                description="只读代码调查：搜索、阅读，回答「X 在哪」「Y 怎么实现」，不修改",
                tool_names=["read_file", "run_command"],
                instructions=EXPLORE_INSTRUCTIONS,
                source="built-in",
            ),
            AgentType(
                name="plan",
                description="只读方案设计：步骤、关键文件和风险，不修改",
                tool_names=["read_file", "run_command"],
                instructions=PLAN_INSTRUCTIONS,
                source="built-in",
            ),
            AgentType(
                name="general",
                description="可读写文件、执行命令的通用子 Agent，适合独立子任务",
                tool_names=list(SUBAGENT_TOOL_FUNCS),
                instructions=GENERAL_INSTRUCTIONS,
                source="built-in",
            ),
            AgentType(
                name="review",
                description="只读代码审查：基于 diff 输出 JSON findings",
                tool_names=["read_file", "run_command"],
                instructions=REVIEW_INSTRUCTIONS,
                source="built-in",
            ),
        ):
            self._types[atype.name] = atype

    def load_custom(self, agents_dir: Path) -> list[AgentType]:
        """自定义类型不能覆盖内置名；tools 必须是 SUBAGENT_TOOL_FUNCS 子集。"""
        loaded: list[AgentType] = []
        if not agents_dir.is_dir():
            return loaded
        for path in sorted(agents_dir.glob("*.md")):
            fields, body = parse_frontmatter(path)
            if not fields:
                continue
            name = fields.get("name", "")
            description = fields.get("description", "")
            if not name or not description or not body:
                continue
            if name in self._types:
                continue
            tools = _parse_tools_field(fields.get("tools"))
            if (fields.get("tools") or "").strip() and not tools:
                continue
            atype = AgentType(
                name=name,
                description=description,
                tool_names=tools,
                instructions=body,
                source=str(path),
            )
            self._types[name] = atype
            loaded.append(atype)
        return loaded

    def get(self, name: str) -> AgentType | None:
        return self._types.get(name)

    def list(self) -> list[AgentType]:
        return list(self._types.values())

    def format_listing(self) -> str:
        return "\n".join(
            f"- {atype.name}：{atype.description}（可用工具：{', '.join(atype.tool_names)}）"
            for atype in self._types.values()
        )

    def ensure_agent(self, atype: AgentType) -> Agent:
        """每种类型只建一个 pydantic-ai Agent，共享权限 hook。"""
        if atype.agent is None:
            from my_code_agent.llm import build_chat_model, build_model_settings

            atype.agent = Agent(
                build_chat_model(self._settings),
                instructions=[atype.instructions, _sub_env_context],
                model_settings=build_model_settings(self._settings),
                tools=_build_tools(atype.tool_names),
                deps_type=AgentDeps,
                capabilities=[self._hooks],
            )
        return atype.agent


def _parse_tools_field(value: str | None) -> list[str]:
    """空 tools 表示全套 SUBAGENT_TOOL_FUNCS；未知名丢掉。"""
    names = [n.strip() for n in (value or "").replace("，", ",").split(",") if n.strip()]
    if not names:
        return list(SUBAGENT_TOOL_FUNCS)
    return [n for n in names if n in SUBAGENT_TOOL_FUNCS]
