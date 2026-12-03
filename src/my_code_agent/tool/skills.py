"""Skill 发现与 load_skill。只读 SKILL.md，不 import 技能目录里的 Python。"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.exceptions import ModelRetry

from my_code_agent.interfaces.skills import SkillInfo
from my_code_agent.interfaces.tools import ToolSpec

from .registry import ToolRegistry

PROJECT_SKILLS_SUBDIR = Path(".my-code-agent") / "skills"
FRONTMATTER_MAX_LINES = 100
MAX_NAME_CHARS = 64
MAX_DESCRIPTION_CHARS = 1024
SKILL_NAME_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def _decode_scalar(value: str) -> str:
    text = value.strip()
    if len(text) >= 2 and text[0] == text[-1] == '"':
        try:
            return str(json.loads(text))
        except (json.JSONDecodeError, TypeError):
            return text[1:-1]
    if len(text) >= 2 and text[0] == text[-1] == "'":
        return text[1:-1].replace("''", "'")
    return text


def _read_frontmatter(path: Path) -> dict[str, str]:
    """发现阶段只读头，不把说明书正文装进内存。"""
    try:
        with open(path, encoding="utf-8") as fh:
            if fh.readline().strip() != "---":
                return {}
            fields: dict[str, str] = {}
            for _ in range(FRONTMATTER_MAX_LINES):
                line = fh.readline()
                if not line:
                    return {}
                if line.strip() == "---":
                    return fields
                if line.lstrip().startswith("#"):
                    continue
                key, sep, value = line.partition(":")
                if sep:
                    fields[key.strip()] = _decode_scalar(value)
    except (OSError, UnicodeError):
        return {}
    return {}


def is_valid_skill_metadata(fields: dict[str, str], directory_name: str) -> bool:
    name = fields.get("name", "")
    description = fields.get("description", "")
    return (
        name == directory_name
        and 0 < len(name) <= MAX_NAME_CHARS
        and SKILL_NAME_PATTERN.fullmatch(name) is not None
        and 0 < len(description) <= MAX_DESCRIPTION_CHARS
        and "<" not in name
        and ">" not in name
        and "<" not in description
        and ">" not in description
    )


def scan_skill_root(root: Path, source: str) -> list[SkillInfo]:
    """只认 root/<name>/SKILL.md，更深的目录当资源。"""
    try:
        directories = sorted(path for path in root.iterdir() if path.is_dir())
    except OSError:
        return []
    found: list[SkillInfo] = []
    for directory in directories:
        path = directory / "SKILL.md"
        if not path.is_file():
            continue
        fields = _read_frontmatter(path)
        if not is_valid_skill_metadata(fields, directory.name):
            continue
        found.append(
            SkillInfo(
                name=fields["name"],
                description=fields["description"],
                path=path,
                source=source,
            )
        )
    return found


def discover_skills(*, user_root: Path, project_root: Path) -> list[SkillInfo]:
    """先用户级、再项目级；同名以项目覆盖。用户级在 CODE_AGENT_HOME，不在 ~。"""
    by_name = {skill.name: skill for skill in scan_skill_root(user_root, "user")}
    for skill in scan_skill_root(project_root, "project"):
        by_name[skill.name] = skill
    return sorted(by_name.values(), key=lambda skill: skill.name)


def format_skill_listing(skills: list[SkillInfo]) -> str:
    """注入 system 的轻量名单，不含 SKILL.md 正文。"""
    if not skills:
        return ""
    lines = ["可用 skills（此处只有名称和简述）："]
    lines.extend(f"- {skill.name}: {skill.description}" for skill in skills)
    lines.extend(
        [
            "",
            "任务能对上某个 skill 时，动手前先 load_skill 读说明书；不要加载无关项。",
        ]
    )
    return "\n".join(lines)


def _read_body(path: Path) -> str:
    content = path.read_text(encoding="utf-8")
    lines = content.splitlines()
    if not lines or lines[0].strip() != "---":
        return content.strip()
    for index, line in enumerate(lines[1:], start=1):
        if line.strip() == "---":
            return "\n".join(lines[index + 1 :]).strip()
    return content.strip()


def read_skill(name: str, *, user_root: Path, project_root: Path) -> str:
    skills = {skill.name: skill for skill in discover_skills(user_root=user_root, project_root=project_root)}
    skill = skills.get((name or "").strip())
    if skill is None:
        available = ", ".join(skills) or "（无）"
        raise ModelRetry(f"未知 skill：{name}。可用：{available}")
    try:
        body = _read_body(skill.path)
    except (OSError, UnicodeError) as exc:
        raise ModelRetry(f"无法读取 skill {name}：{exc}") from exc
    if not body:
        raise ModelRetry(f"skill {name} 没有指令正文")
    return f"skill {skill.name} 的根目录：{skill.path.parent}\n\n{body}"


class SkillCatalog:
    def __init__(self, *, user_root: Path, project_root: Path) -> None:
        self.user_root = Path(user_root)
        self.project_root = Path(project_root)

    def list(self) -> list[SkillInfo]:
        return discover_skills(user_root=self.user_root, project_root=self.project_root)

    def format_listing(self) -> str:
        return format_skill_listing(self.list())

    def read(self, name: str) -> str:
        return read_skill(name, user_root=self.user_root, project_root=self.project_root)


def load_skill(ctx: RunContext[Any], name: str) -> str:
    """任务匹配某个 skill 后，读取它的完整说明书。

    只返回 SKILL.md 正文和根目录路径，不会 import 或执行技能目录里的代码。

    Args:
        name: 可用 skills 清单里的准确名称
    """
    catalog = getattr(ctx.deps, "skill_catalog", None)
    if catalog is None:
        raise ModelRetry("当前会话没有 skill 目录")
    return catalog.read(name)


def register(registry: ToolRegistry) -> None:
    registry.add(
        ToolSpec(
            name="load_skill",
            handler=load_skill,
            readonly=True,
            description="按名称加载 skill 说明书正文。",
        )
    )
