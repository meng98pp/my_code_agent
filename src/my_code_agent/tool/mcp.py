"""MCP：两级 json 合并，连上的 server 作为 toolsets 并进同一轮请求。单路失败不阻断。"""

from __future__ import annotations

import asyncio
import json
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


def tool_prefix(server_id: str) -> str:
    """PrefixedToolset 会再拼一个下划线，最终工具名 mcp__<server>__<tool>。"""
    return f"mcp__{server_id}_"


def read_mcp_servers(path: Path) -> dict[str, dict[str, Any]]:
    """读一份 Claude 风格 mcp.json。坏文件当成空，不抛给启动流程。"""
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    servers = data.get("mcpServers") if isinstance(data, dict) else None
    if not isinstance(servers, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for name, spec in servers.items():
        key = str(name).strip()
        if key and isinstance(spec, dict):
            out[key] = spec
    return out


def merge_mcp_servers(user: dict[str, dict[str, Any]], project: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """项目级同名覆盖用户级。"""
    merged = dict(user)
    merged.update(project)
    return merged


@dataclass
class ServerRecord:
    server_id: str
    server: Any
    toolset: Any
    transport: str = ""
    status: str = "pending"
    error: str = ""
    tool_names: list[str] = field(default_factory=list)


class McpRegistry:
    """由 App 持有，避免模块级 RECORDS。"""

    def __init__(
        self,
        *,
        user_config: Path,
        project_config: Path,
        log_dir: Path,
        init_timeout: float = 30.0,
    ) -> None:
        self.user_config = Path(user_config)
        self.project_config = Path(project_config)
        self.log_dir = Path(log_dir)
        self.init_timeout = init_timeout
        self.records: list[ServerRecord] = []
        self._stack = AsyncExitStack()

    def load_servers(self) -> None:
        specs = merge_mcp_servers(
            read_mcp_servers(self.user_config),
            read_mcp_servers(self.project_config),
        )
        self.records = []
        for server_id, spec in specs.items():
            record = self._build_record(server_id, spec)
            if record is not None:
                self.records.append(record)

    def _build_record(self, server_id: str, spec: dict[str, Any]) -> ServerRecord | None:
        try:
            server, transport = _make_server(server_id, spec, self.log_dir, self.init_timeout)
        except Exception as exc:
            return ServerRecord(
                server_id=server_id,
                server=None,
                toolset=None,
                transport=_describe_spec(spec),
                status="failed",
                error=_innermost_error(exc),
            )
        prefix = tool_prefix(server_id)
        toolset = _prefixed(server, prefix)
        return ServerRecord(
            server_id=server_id,
            server=server,
            toolset=toolset,
            transport=transport,
        )

    async def startup(self) -> str:
        """并发连接；单个失败只记状态。"""
        self.load_servers()
        if self.records:
            await asyncio.gather(*(self._connect(record) for record in self.records))
        return self.startup_summary()

    async def _connect(self, record: ServerRecord) -> None:
        if record.status == "failed" or record.toolset is None:
            return
        try:
            await self._stack.enter_async_context(record.toolset)
            tools = await record.server.list_tools()
            prefix = tool_prefix(record.server_id)
            record.tool_names = [f"{prefix}_{tool.name}" for tool in tools]
            record.status = "connected"
        except Exception as exc:
            record.status = "failed"
            record.error = _innermost_error(exc)

    async def shutdown(self) -> None:
        try:
            await self._stack.aclose()
        except Exception:
            pass
        self._stack = AsyncExitStack()

    def active_toolsets(self) -> list[Any]:
        return [record.toolset for record in self.records if record.status == "connected" and record.toolset is not None]

    def startup_summary(self) -> str:
        connected = [r for r in self.records if r.status == "connected"]
        failed = [r for r in self.records if r.status == "failed"]
        parts: list[str] = []
        if connected:
            parts.append(
                "已连接 MCP："
                + "、".join(f"{r.server_id}（{len(r.tool_names)} 个工具）" for r in connected)
            )
        if failed:
            parts.append("连接失败：" + "、".join(r.server_id for r in failed) + "（详情见 /mcp）")
        return "；".join(parts)

    def format_status(self) -> str:
        if not self.records:
            return (
                "未配置任何 MCP server。"
                f"可在项目 {self.project_config} 或数据根 {self.user_config} 添加 mcpServers。"
            )
        blocks: list[str] = []
        for record in self.records:
            head = f"{record.server_id}  {record.transport}".rstrip()
            if record.status == "connected":
                lines = [head, f"  已连接，{len(record.tool_names)} 个工具"]
                lines.extend(f"    - {name}" for name in record.tool_names)
            elif record.status == "failed":
                lines = [head, f"  连接失败：{record.error}"]
            else:
                lines = [head, f"  状态：{record.status}"]
            blocks.append("\n".join(lines))
        return "\n\n".join(blocks)


def _innermost_error(exc: BaseException) -> str:
    current: BaseException = exc
    while getattr(current, "exceptions", None):
        nested = current.exceptions
        if not nested:
            break
        current = nested[0]
    text = str(current)
    return f"{type(current).__name__}: {text}" if text else type(current).__name__


def _describe_spec(spec: dict[str, Any]) -> str:
    if spec.get("command"):
        args = spec.get("args") or []
        return "stdio: " + " ".join([str(spec["command"]), *[str(a) for a in args]])
    if spec.get("url"):
        return f"http: {spec['url']}"
    return ""


def _prefixed(server: Any, prefix: str) -> Any:
    prefixed = getattr(server, "prefixed", None)
    if callable(prefixed):
        return prefixed(prefix)
    try:
        from pydantic_ai.toolsets import PrefixedToolset

        return PrefixedToolset(server, prefix)
    except Exception:
        return server


def _make_server(server_id: str, spec: dict[str, Any], log_dir: Path, init_timeout: float) -> tuple[Any, str]:
    from pydantic_ai.mcp import MCPToolset, StdioTransport

    command = spec.get("command")
    url = spec.get("url")
    if command:
        args = [str(a) for a in (spec.get("args") or [])]
        env = spec.get("env") if isinstance(spec.get("env"), dict) else None
        try:
            transport = StdioTransport(command=str(command), args=args, env=env)
        except TypeError:
            transport = StdioTransport(str(command), args)
        log_dir.mkdir(parents=True, exist_ok=True)
        if hasattr(transport, "log_file"):
            transport.log_file = log_dir / f"{server_id}.log"
        server = _mcp_toolset(transport, server_id, init_timeout)
        return server, "stdio: " + " ".join([str(command), *args])
    if url:
        transport = _http_transport(str(url))
        server = _mcp_toolset(transport, server_id, init_timeout)
        return server, f"http: {url}"
    raise ValueError("mcp server 需要 command 或 url")


def _mcp_toolset(transport: Any, server_id: str, init_timeout: float) -> Any:
    from pydantic_ai.mcp import MCPToolset

    for kwargs in (
        {"id": server_id, "include_instructions": True, "init_timeout": init_timeout},
        {"id": server_id, "init_timeout": init_timeout},
        {"id": server_id},
        {},
    ):
        try:
            return MCPToolset(transport, **kwargs)
        except TypeError:
            continue
    return MCPToolset(transport)


def _http_transport(url: str) -> Any:
    mcp = __import__("pydantic_ai.mcp", fromlist=["*"])
    for name in ("SSEServer", "SSEServerStdio", "StreamableHTTPTransport"):
        cls = getattr(mcp, name, None)
        if cls is None:
            continue
        try:
            return cls(url=url)
        except TypeError:
            try:
                return cls(url)
            except Exception:
                continue
    raise ValueError(f"无法为 MCP url 构造 transport：{url}")
