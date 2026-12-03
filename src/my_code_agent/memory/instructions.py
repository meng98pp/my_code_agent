"""记忆约定。类型名对齐参考；正文自写。禁止把 MEMORY.md 全文拼进 system。"""

from __future__ import annotations

from my_code_agent.memory.store import FileMemoryStore


def render_memory_instructions(store: FileMemoryStore) -> str:
    directory = store.memory_dir()
    index = store.index_path()
    return (
        "# 长期记忆\n"
        f"持久记忆目录：{directory}。目录已存在，直接 write_file / edit_file / read_file，不要 mkdir。\n"
        f"索引路径（照抄，不要自己拼）：{index}\n"
        "MEMORY.md 是磁盘索引，**不会**整份注入 system；相关条目由检索召回后再出现。\n"
        "用户明确要求记住：立刻按类型写入。要求忘掉：找到对应文件清空或删掉索引行。\n"
        "\n"
        "## 类型（四选一）\n"
        "- user：身份、职责、偏好、知识背景\n"
        "- feedback：对你工作方式的纠正或认可，记下规则、Why、How to apply\n"
        "- project：项目在做什么、谁负责、时间点；相对日期改成绝对日期\n"
        "- reference：外部系统里的资源位置和用途\n"
        "\n"
        "## 不要记（即使用户口令要求）\n"
        "仓库里读得到的风格/架构/路径、git 历史、调试结论、AGENTS.md 已有内容、"
        "进行中的临时任务状态。用户要你存活动总结时，只留意外的、非显然的那部分。\n"
        "\n"
        "## 怎么存\n"
        "先写独立 markdown（frontmatter：name / description / type），再在 MEMORY.md 加一行"
        "`- [标题](文件.md) — 钩子`，每条一行、150 字内，不要把正文写进索引。\n"
        "按主题组织，先更新旧文件再新建。过时就改或删。\n"
        "\n"
        "## 引用前先核对\n"
        "记忆是快照。提到的路径、函数先确认还在。和当前观察冲突时以当下为准，并修正那条记忆。"
    )
