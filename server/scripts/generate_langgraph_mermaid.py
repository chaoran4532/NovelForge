from __future__ import annotations

import sys
import warnings
from collections.abc import Callable
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]
SERVER_ROOT = REPO_ROOT / "server"
SRC_ROOT = SERVER_ROOT / "src"
OUTPUT_PATH = REPO_ROOT / "docs" / "langgraph-workflows.md"

if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

warnings.filterwarnings("ignore", category=DeprecationWarning)
warnings.filterwarnings("ignore", category=PendingDeprecationWarning)
warnings.filterwarnings("ignore", message="The default value of `allowed_objects` will change.*")
warnings.simplefilter("ignore")

GraphBuilder = Callable[[], object]


def load_subgraphs() -> list[tuple[str, str, GraphBuilder]]:
    with redirect_stderr(StringIO()):
        from novel_forge_server.continue_writing import build_continue_writing_state_graph
        from novel_forge_server.planning_workflow import build_planning_workflow_graph
        from novel_forge_server.workflows.agent_graph import (
            build_agent_chat_state_graph,
            build_agent_orchestrator_state_graph,
            build_agent_route_state_graph,
        )
        from novel_forge_server.workflows.rewrite_graph import build_rewrite_state_graph
        from novel_forge_server.workflows.consistency_graph import build_consistency_check_graph

    return [
        (
            "ContinueWritingGraph",
            "续写正文 — entity_linking → chapter_intent → context_composer → constraints → rule_stack → writer → enhanced_reviewer/AI 腔质量闸 → [retry?] → auto_linker → patch_safety。",
            build_continue_writing_state_graph,
        ),
        (
            "PlanningWorkflowGraph",
            "规划扩展 / 对齐 — 按 workflow+mode 分支到 c2s / s2b / reconcile，含 planning_reviewer + revision loop。",
            build_planning_workflow_graph,
        ),
        (
            "AgentChatGraph",
            "自由对话 Agent — RAG → prompt → LLM → action 解析。",
            build_agent_chat_state_graph,
        ),
        (
            "RewriteGraph",
            "选区改写 — prompt → LLM → patch_builder → response。",
            build_rewrite_state_graph,
        ),
        (
            "ConsistencyCheckGraph",
            "事实一致性检查 — retrieve → LLM 冲突检测 → conflict report + proposals。",
            build_consistency_check_graph,
        ),
        (
            "AgentOrchestratorGraph",
            "Orchestrator 入口 — intake → planner → retrieve → agent loop controller → tool executor → observe → should_continue；multi_chapter_write 内部使用 EvidencePack + Writer + 并行 reviewer + Coordinator + PatchSafety。",
            build_agent_orchestrator_state_graph,
        ),
        (
            "AgentRouterGraph",
            "兼容调试用轻量路由。",
            build_agent_route_state_graph,
        ),
    ]


def main() -> None:
    subgraphs = load_subgraphs()

    sections: list[str] = [
        "# LangGraph Workflows",
        "",
        "> 本文件由 `server/scripts/generate_langgraph_mermaid.py` 生成。",
        "> 所有 Mermaid 内容来自当前后端 LangGraph compiled graph 的 `get_graph().draw_mermaid()`。",
        "",
        "## System Overview",
        "",
        "顶层 SystemGraph 通过 wrapper node 调用各受控子图。`intake` 先做规则优先识别；歧义请求进入 `planner`；`risk_gate` 补充风险和 reviewer 要求；`route` 根据 `task_plan.primary_task` 分发到对应子图。",
        "",
    ]

    # SystemGraph overview
    try:
        with redirect_stderr(StringIO()):
            from novel_forge_server.workflows.system_graph import build_system_graph
        system_graph = build_system_graph()
        system_mermaid = system_graph.get_graph().draw_mermaid().strip()
        sections.extend([
            "```mermaid",
            system_mermaid,
            "```",
            "",
        ])
    except Exception as exc:
        sections.append(f"> SystemGraph 编译失败：{exc}")
        sections.append("")

    sections.extend([
        "## Subgraph List",
        "",
    ])
    for name, description, _ in subgraphs:
        sections.append(f"- **{name}**：{description}")
    sections.append("")

    for name, description, builder in subgraphs:
        graph = builder()
        mermaid = graph.get_graph().draw_mermaid().strip()
        sections.extend([
            f"## {name}",
            "",
            description,
            "",
            "```mermaid",
            mermaid,
            "```",
            "",
        ])

    OUTPUT_PATH.write_text("\n".join(sections), encoding="utf-8")
    print(f"Wrote {OUTPUT_PATH.relative_to(REPO_ROOT)} ({len(sections)} lines)")


if __name__ == "__main__":
    main()
