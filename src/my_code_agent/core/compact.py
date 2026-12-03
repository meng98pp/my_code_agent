"""上下文压缩：一次无工具模型调用，用摘要 + 最近已读文件替换 history。"""

from __future__ import annotations

import os
import re
import uuid
from typing import Any

from pydantic_ai import Agent
from pydantic_ai.messages import ModelRequest, ModelResponse, ToolCallPart, ToolReturnPart, UserPromptPart

from my_code_agent.interfaces.events import EVENT_TEXT, AgentEvent
from my_code_agent.llm import build_chat_model
from my_code_agent.tool.file import read_and_register
from my_code_agent.tool.file_state import ReadFileState

CONTEXT_WINDOW = 131_072 #128k上下文
COMPACT_OUTPUT_RESERVE = 20_000 #保留20k输出余量
AUTO_COMPACT_BUFFER = 10_000 #10k自动压缩缓冲区
MAX_COMPACT_FAILURES = 3 #最大压缩失败次数
RESTORE_MAX_FILES = 5 #恢复最多5个文件
RESTORE_MAX_CHARS = 30_000 #恢复最多30k字符

COMPACT_PROMPT = (
    "重要：只输出纯文本，不要调用任何工具。\n\n"
    "上面的对话已经包含你需要的全部信息。不要使用任何工具；工具调用会被拒绝，"
    "并且会浪费你唯一的回合。整段回复必须是纯文本：先一个 <analysis> 块，再一个 <summary> 块。\n\n"
    "为到目前为止的对话写一份详细摘要，保留用户的明确请求和已经做过的事，"
    "技术细节要够后续工作无缝接上。本条压缩指令本身不属于对话，不要总结它、不要引用它。\n\n"
    "先在 <analysis> 里按时间顺序整理：用户请求、处理方式、关键决策、文件名与代码、报错与修复。\n\n"
    "再在 <summary> 里写出正式摘要，包含：\n"
    "1. 主要请求和意图\n"
    "2. 关键技术概念\n"
    "3. 查看、修改、新建过的文件与关键代码片段\n"
    "4. 错误与修复（含用户要求换做法的反馈）\n"
    "5. 全部用户消息原文（不含工具结果和本指令）\n"
    "6. 当前工作与下一步，并引用最近几条原文\n\n"
    "再次提醒：不要调用工具。只输出 <analysis> 然后 <summary>。"
)

SUMMARY_WRAPPER = (
    "本会话由一段因上下文写满而被压缩的对话延续而来，以下是之前对话的摘要：\n\n"
    "{summary}\n\n"
    "如果摘要里缺少细节（代码片段、报错原文等），可以用 read_file 读取压缩前的完整记录：{transcript}\n"
    "请基于这份摘要继续工作。不要向用户复述摘要，直接从中断处接着干。"
)


def compact_threshold() -> int:
    return CONTEXT_WINDOW - COMPACT_OUTPUT_RESERVE - AUTO_COMPACT_BUFFER


def context_tokens(history: list[Any]) -> int:
    """用最近一条带 usage 的模型回复估算：input 覆盖当轮发出去的内容。"""
    for msg in reversed(history):
        usage = getattr(msg, "usage", None)
        if usage is None:
            continue
        inp = int(getattr(usage, "input_tokens", 0) or 0)
        out = int(getattr(usage, "output_tokens", 0) or 0)
        if inp:
            return inp + out
    return 0


def extract_summary(text: str) -> str:
    """先剥 <analysis>（草稿里可能提到 summary 标签），再取 <summary>。"""
    text = re.sub(r"<analysis>.*?</analysis>", "", text, flags=re.DOTALL)
    match = re.search(r"<summary>(.*?)</summary>", text, re.DOTALL)
    text = match.group(1) if match else text
    return re.sub(r"</?(analysis|summary)>", "", text).strip()


def build_summary_message(summary: str, transcript_path: Any) -> ModelRequest:
    content = SUMMARY_WRAPPER.format(summary=summary, transcript=transcript_path)
    return ModelRequest(parts=[UserPromptPart(content=content)])


def restore_file_messages(old_state: ReadFileState, new_state: ReadFileState) -> list:
    """恢复最近最多 5 个已读文件、总字符 ≤30000，伪装成 read_file 对。"""
    picked: list[str] = []
    used = 0
    for path in reversed(old_state.paths()):
        try:
            size = os.path.getsize(path)
        except OSError:
            continue
        if len(picked) >= RESTORE_MAX_FILES or used + size > RESTORE_MAX_CHARS:
            break
        picked.append(path)
        used += size
    picked.reverse()
    messages: list = []
    for path in picked:
        if not os.path.isfile(path):
            continue
        try:
            numbered = read_and_register(new_state, path)
        except (OSError, UnicodeDecodeError):
            continue
        call_id = "restore_" + uuid.uuid4().hex[:8]
        messages.append(
            ModelResponse(
                parts=[ToolCallPart(tool_name="read_file", args={"path": path}, tool_call_id=call_id)]
            )
        )
        messages.append(
            ModelRequest(
                parts=[ToolReturnPart(tool_name="read_file", content=numbered, tool_call_id=call_id)]
            )
        )
    return messages


async def run_compact(
    *,
    session: Any,
    settings: Any,
    store: Any,
    read_file_state: ReadFileState,
    file_history: Any,
    sink: Any,
    custom_instructions: str = "",
) -> ReadFileState | None:
    if not session.history:
        _emit(sink, "当前会话还没有对话内容，无需压缩")
        return None
    prompt = COMPACT_PROMPT
    extra = custom_instructions.strip()
    if extra:
        prompt += "\n\n补充要求：\n" + extra
    _emit(sink, "正在压缩上下文，可能需要一会儿...")
    agent = Agent(build_chat_model(settings), tools=[])
    result = await agent.run(prompt, message_history=session.history)
    output = getattr(result, "output", None) or str(result)
    summary = extract_summary(str(output))
    usage = getattr(result, "usage", None)
    if callable(usage):
        usage = usage()
    if usage is not None:
        session.input_tokens += int(getattr(usage, "input_tokens", 0) or 0)
        session.output_tokens += int(getattr(usage, "output_tokens", 0) or 0)
        before = int(getattr(usage, "input_tokens", 0) or 0)
    else:
        before = context_tokens(session.history)
    transcript_path = store.archive(session.session_id)
    old_state = read_file_state
    new_state = ReadFileState()
    restored = restore_file_messages(old_state, new_state)
    session.history = [build_summary_message(summary, transcript_path)] + restored
    store.rewrite(session.session_id, session.history)
    if file_history is not None and getattr(file_history, "checkpoints", None):
        file_history.drop_from(file_history.checkpoints[0])
    session.surfaced_memories = set()
    session.last_api_calls = []
    session.compact_failures = 0
    n_files = len(restored) // 2
    _emit(
        sink,
        f"压缩完成：压缩前上下文约 {before:,} tokens，已重建为一份摘要 + {n_files} 个最近读过的文件\n"
        f"完整对话已存档：{transcript_path}",
    )
    return new_state


async def auto_compact_if_needed(
    *,
    session: Any,
    settings: Any,
    store: Any,
    read_file_state: ReadFileState,
    file_history: Any,
    sink: Any,
) -> ReadFileState | None:
    """越过水位线则压缩；失败不阻断，连续 3 次后本会话停止。返回新的 ReadFileState（若压缩成功）。"""
    if session.compact_failures >= MAX_COMPACT_FAILURES:
        return None
    used = context_tokens(session.history)
    threshold = compact_threshold()
    if used < threshold:
        return None
    _emit(sink, f"上下文接近上限（{used:,} / {threshold:,} tokens），自动压缩中")
    try:
        new_state = await run_compact(
            session=session,
            settings=settings,
            store=store,
            read_file_state=read_file_state,
            file_history=file_history,
            sink=sink,
        )
        session.compact_failures = 0
        return new_state
    except Exception as exc:
        session.compact_failures += 1
        _emit(sink, f"自动压缩失败（{type(exc).__name__}: {exc}），继续对话")
        if session.compact_failures >= MAX_COMPACT_FAILURES:
            _emit(sink, "自动压缩已连续失败多次，本会话不再尝试")
        return None


def _emit(sink: Any, text: str) -> None:
    if sink is None or not text:
        return
    sink.emit(AgentEvent(kind=EVENT_TEXT, text=text))
