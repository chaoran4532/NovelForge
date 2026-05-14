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


def load_graph_builders() -> list[tuple[str, str, GraphBuilder]]:
    with redirect_stderr(StringIO()):
        from novel_forge_server.continue_writing import build_continue_writing_state_graph
        from novel_forge_server.planning_workflow import build_planning_workflow_graph
        from novel_forge_server.workflows.agent_graph import (
            build_agent_chat_state_graph,
            build_agent_orchestrator_state_graph,
            build_agent_route_state_graph,
        )
        from novel_forge_server.workflows.rewrite_graph import build_rewrite_state_graph

    return [
        (
            "AgentOrchestratorGraph",
            "`/agent/chat` 的后端总控入口，负责识别意图、选择受控子 workflow 并汇总响应。",
            build_agent_orchestrator_state_graph,
        ),
        (
            "ContinueWritingGraph",
            "`/generate mode=continue` 续写正文，包含 RAG、规划约束、Writer、Reviewer 和 patch。",
            build_continue_writing_state_graph,
        ),
        (
            "PlanningWorkflowGraph",
            "`/planning/expand` 与 `/planning/reconcile` 的规划扩展 / 反向对齐 workflow。",
            build_planning_workflow_graph,
        ),
        (
            "AgentRouterGraph",
            "`/agent/route` 的兼容调试用轻量 Request Planner。",
            build_agent_route_state_graph,
        ),
        (
            "AgentChatGraph",
            "Orchestrator 调用的普通 Agent Chat 子 workflow，包含 RAG、prompt、模型调用和 action 解析。",
            build_agent_chat_state_graph,
        ),
        (
            "RewriteGraph",
            "`/rewrite` 选区改写 workflow，生成单操作 patch。",
            build_rewrite_state_graph,
        ),
    ]


def main() -> None:
    graph_builders = load_graph_builders()
    sections = [
        "# LangGraph Workflows",
        "",
        "> 本文件由 `server/scripts/generate_langgraph_mermaid.py` 生成。",
        "> Mermaid 内容来自当前后端 LangGraph compiled graph 的 `get_graph().draw_mermaid()`。",
        "",
        "当前只包含代码中已经实现并可编译的 LangGraph graph；尚未实现的 Project / World / Arc / Plotline 等规划子图不会出现在这里。",
        "",
        "## Graph 列表",
        "",
    ]

    for name, description, _ in graph_builders:
        sections.append(f"- `{name}`：{description}")

    sections.append("")

    for name, description, builder in graph_builders:
        graph = builder()
        mermaid = graph.get_graph().draw_mermaid().strip()
        sections.extend(
            [
                f"## {name}",
                "",
                description,
                "",
                "```mermaid",
                mermaid,
                "```",
                "",
            ]
        )

    OUTPUT_PATH.write_text("\n".join(sections), encoding="utf-8")
    print(f"Wrote {OUTPUT_PATH.relative_to(REPO_ROOT)}")


if __name__ == "__main__":
    main()
