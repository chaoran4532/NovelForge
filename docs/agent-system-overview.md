# NovelForge Agent System Overview

> 由 `server/scripts/generate_langgraph_mermaid.py` 生成的各图拓扑见 [langgraph-workflows.md](langgraph-workflows.md)。

## 整体架构

```mermaid
---
config:
  layout: elk
---
graph TB
    subgraph User["用户交互"]
        chat["/agent/chat<br/>自然语言对话"]
        slash["斜杠命令 /continue /rewrite /expand /reconcile /check"]
        api["独立 API 端点<br/>/generate /rewrite /planning/expand 等"]
    end

    subgraph Orchestrator["AgentOrchestratorGraph"]
        intake["request_intake<br/>接收请求，构建 prompt"]
        planner["planner<br/>LLM 解析意图 → task_plan<br/>含 primary_task / risk_level / budget / tools"]
        risk_gate["risk gate<br/>根据 risk_level + 任务类型<br/>确定 required_reviewers"]
        retrieve["retrieve_context<br/>HybridRetriever"]
        loop["agent_loop_controller<br/>选择受控工具"]
        tool["tool_executor<br/>执行白名单工具"]
        observe["observe<br/>记录 observation / actions / proposals"]
        should_continue["should_continue<br/>预算 / 完成条件"]
    end

    subgraph SubGraphs["受控子 Graph"]
        continue_w["ContinueWritingGraph<br/>续写正文"]
        planning["PlanningWorkflowGraph<br/>规划扩展 / 反向对齐"]
        agent_chat["AgentChatGraph<br/>自由对话 + 文件操作"]
        consistency["ConsistencyCheckGraph<br/>事实一致性检查"]
        rewrite["RewriteGraph<br/>选区改写"]
    end

    subgraph Infrastructure["基础设施"]
        hybrid["HybridRetriever<br/>Entity Linking + Planning + Graph<br/>+ FTS/BM25 + Vector"]
        sqlite[("SQLite<br/>Entities / Chunks<br/>Planning Assets / Edges")]
        chroma[("ChromaDB<br/>Vector Index")]
        trace[("Trace Store<br/>JSON traces")]
        provider["LLM Provider<br/>OpenAI-compatible API"]
    end

    chat --> intake
    slash -->|"作为普通消息进入 planner"| planner
    api --> continue_w
    api --> rewrite
    api --> planning
    api --> consistency

    intake --> planner --> risk_gate --> retrieve --> loop
    loop --> tool --> observe --> should_continue
    should_continue -->|"continue"| loop
    should_continue -->|"finish"| User
    tool -->|"continue_current_file"| continue_w
    tool -->|"planning_expand / planning_reconcile"| planning
    tool -->|"agent_chat"| agent_chat

    continue_w --> hybrid
    planning --> hybrid
    agent_chat --> hybrid
    consistency --> hybrid
    hybrid --> sqlite
    hybrid --> chroma

    continue_w --> provider
    planning --> provider
    agent_chat --> provider
    consistency --> provider
    rewrite --> provider

    continue_w --> trace
    planning --> trace
    agent_chat --> trace
    consistency --> trace
    rewrite --> trace
```

## AgentOrchestratorGraph

```
request_intake → planner → retrieve_context → agent_loop_controller → tool_executor → observe → should_continue
                                                         ↑                                  ↓
                                                         └──────────── continue ────────────┘
should_continue → response_builder → save_trace
                      ↓ 所有节点 → error_response → END
```

| 步骤 | 说明 |
|------|------|
| `request_intake` | 构建 planner prompt，含当前文件、vault 列表、用户消息 |
| `planner` | LLM 输出 `task_plan`（或兼容 `target_workflow`），含 risk_level / required_reviewers / budget / allowed_tools |
| `risk_gate` | 非 LLM 节点，根据 risk_level + 任务类型补充 required_reviewers |
| `retrieve_context` | 调用 HybridRetriever 获取 RAG 上下文 |
| `agent_loop_controller` | 根据 task_plan、observations 和预算选择下一个受控工具 |
| `tool_executor` | 执行白名单工具：retrieve_context / agent_chat / continue / planning / build_evidence_pack / write_chapter / review_and_coordinate / patch_safety / build_file_action |
| `observe` | 标准化工具结果，累计 actions、proposal_suggestions、warnings 和 trace step |
| `should_continue` | 根据 finish、预算和任务完成度决定继续循环或结束 |
| `response_builder` | 组装最终 AgentChatResponse |
| `save_trace` | 持久化 trace |

**primary_task**：`planning_expand` / `planning_reconcile` / `continue_current_file` / `general_agent_chat` / `multi_chapter_write` / `clarify_or_unsupported`

**多章节写作**：`multi_chapter_write` 会在 Orchestrator 内循环中逐章执行 `retrieve_context → build_evidence_pack → write_chapter → review_and_coordinate → patch_safety → build_file_action`。默认未明确数量时写 2 章，显式要求时最多 3 章；章节摘要写入正文文件 frontmatter 的 `summary` 字段。`review_and_coordinate` 并行运行 Continuity / PlanningAlignment / Style reviewer，并由规则优先的 Coordinator 决定通过、warning、阻断或最多一次返工。用户在第 N 章打开时输入“续写/写第 N+1 章”会作为单章写作创建下一章文件；跳章请求会返回澄清，不生成写入 action。后端仍只返回 `create_file` / `modify_file` actions，由插件授权应用。

## ContinueWritingGraph（非线性）

```mermaid
---
config:
  flowchart:
    curve: linear
---
graph TD;
    __start__([START])
    request_planner(request_planner<br/>构建 intent + query)
    retrieve_context(retrieve_context<br/>HybridRetriever)
    entity_linking(entity_linking<br/>提取链接实体)
    chapter_intent(chapter_intent<br/>生成章节运行时目标)
    context_composer(context_composer<br/>压缩选入上下文)
    planning_constraints(planning_constraints<br/>构建优先级约束)
    rule_stack_builder(rule_stack_builder<br/>整理硬规则/规划/文风规则)
    writer(writer<br/>LLM 生成正文)
    patch_builder(patch_builder<br/>构建 Patch + 确定性检查 + AI 腔检测)
    enhanced_reviewer(enhanced_reviewer<br/>LLM 四项检查:<br/>规划对齐 + Grounding + 一致性 + AI 腔)
    auto_linker(auto_linker<br/>规则: [[wikilinks]] ≤3个)
    patch_safety(patch_safety<br/>规则: 补丁安全检查)
    response_builder(response_builder<br/>组装 GenerationResponse)
    save_trace(save_trace)
    
    __start__ --> request_planner
    request_planner --> retrieve_context
    retrieve_context --> entity_linking
    entity_linking --> chapter_intent
    chapter_intent --> context_composer
    context_composer --> planning_constraints
    planning_constraints --> rule_stack_builder
    rule_stack_builder --> writer
    writer --> patch_builder
    patch_builder --> enhanced_reviewer
    
    enhanced_reviewer -->|"pass / warning"| auto_linker
    enhanced_reviewer -->|"fail && retry<1"| writer
    
    auto_linker --> patch_safety
    patch_safety --> response_builder
    response_builder --> save_trace
    
    style chapter_intent fill:#e6ffe6,stroke:#33cc33
    style context_composer fill:#e6ffe6,stroke:#33cc33
    style rule_stack_builder fill:#e6ffe6,stroke:#33cc33
    style enhanced_reviewer fill:#ffe6cc,stroke:#ff8c00
    style writer fill:#e6f0ff,stroke:#4d94ff
    style auto_linker fill:#e6ffe6,stroke:#33cc33
    style patch_safety fill:#e6ffe6,stroke:#33cc33
```

**关键非线性**：
- `enhanced_reviewer` fail → 回流到 `writer`（最多 1 次重写），附带 reviewer feedback 和 AI 腔检测建议
- `chapter_intent` / `context_composer` / `rule_stack_builder` 将本章目标、选入上下文和硬规则写入 trace，供 Writer / Reviewer 共用
- `entity_linking` / `auto_linker` / `patch_safety` / AI 腔检测为规则节点，无 LLM 开销

## PlanningWorkflowGraph（分支拓扑）

```mermaid
---
config:
  flowchart:
    curve: linear
---
graph TD;
    __start__([START])
    request_planner(request_planner)
    
    retrieve_expand(retrieve_expand)
    retrieve_reconcile(retrieve_reconcile)
    
    prompt_expand_c2s(prompt_expand_c2s<br/>章节→场景列表)
    prompt_expand_s2b(prompt_expand_s2b<br/>场景→Beat)
    prompt_reconcile(prompt_reconcile<br/>正文↔规划对齐)
    
    provider(provider<br/>LLM)
    response_parser(response_parser)
    planning_reviewer(planning_reviewer<br/>规则: 结构检查)
    save_trace(save_trace)
    
    __start__ --> request_planner
    request_planner -->|"expand"| retrieve_expand
    request_planner -->|"reconcile"| retrieve_reconcile
    
    retrieve_expand -->|"chapter_to_scene_list"| prompt_expand_c2s
    retrieve_expand -->|"scene_list_to_beats"| prompt_expand_s2b
    retrieve_reconcile --> prompt_reconcile
    
    prompt_expand_c2s --> provider
    prompt_expand_s2b --> provider
    prompt_reconcile --> provider
    
    provider --> response_parser
    response_parser --> planning_reviewer
    
    planning_reviewer -->|"pass"| save_trace
    planning_reviewer -->|"fail && retry<1"| prompt_expand_c2s
    planning_reviewer -->|"fail && retry<1"| prompt_expand_s2b
    planning_reviewer -->|"fail && retry<1"| prompt_reconcile
    
    style planning_reviewer fill:#ffe6cc,stroke:#ff8c00
    style request_planner fill:#f9f0ff,stroke:#9933ff
```

**关键非线性**：
- `request_planner` → 按 workflow 分支到 expand 或 reconcile 路径
- `retrieve_expand` → 按 mode 分支到 c2s 或 s2b
- `planning_reviewer` fail → 回流到对应 prompt 节点（最多 1 次修订）

## ConsistencyCheckGraph

```
retrieve_context → prompt_builder → provider → response_parser → save_trace
```

- 输入文本 → 检索相关上下文 → LLM 检测冲突 → 输出 Conflicts + Proposals
- **不写文件**，只输出报告和 proposal suggestions
- 端点：`POST /check-consistency`

## AgentChatGraph

```
request_planner → retrieve_context → prompt_builder → provider → response_parser → save_trace
```

- Orchestrator 调用的自由对话 Agent
- 包含 RAG 上下文
- 输出 `AgentChatResponse`（含 actions、proposals、warnings）

## 节点图例

| 颜色 | 含义 | 示例 |
|------|------|------|
| 蓝色 `#e6f0ff` | LLM 调用节点 | writer, provider, planner |
| 橙色 `#ffe6cc` | Reviewer 节点 | enhanced_reviewer, planning_reviewer |
| 绿色 `#e6ffe6` | 规则节点（非 LLM） | auto_linker, patch_safety, entity_linking |
| 紫色 `#f9f0ff` | 路由/分支节点 | request_planner |
| 红色 | error_response | 所有错误路径汇总 |
| 灰色 `#bfb6fc` | 终止节点 | __end__, save_trace |

## 数据流

```
User Request
    │
    ├── /agent/chat ──→ AgentOrchestratorGraph
    │                       │
    │                       ├── task_plan.primary_task = "continue_current_file"
    │                       │       │
    │                       │       └──→ ContinueWritingGraph
    │                       │               │
    │                       │               ├── entity_linking (规则)
    │                       │               ├── chapter_intent / context_composer / rule_stack_builder (规则)
    │                       │               ├── writer (LLM)
    │                       │               ├── enhanced_reviewer (LLM + AI 腔 warnings) ──→ fail → writer (重试)
    │                       │               ├── auto_linker (规则)
    │                       │               └── patch_safety (规则)
    │                       │
    │                       ├── task_plan.primary_task = "planning_expand"
    │                       │       │
    │                       │       └──→ PlanningWorkflowGraph
    │                       │               │
    │                       │               ├── [branch: c2s / s2b]
    │                       │               ├── provider (LLM)
    │                       │               └── planning_reviewer (规则) ──→ fail → prompt (重试)
    │                       │
    │                       ├── task_plan.primary_task = "general_agent_chat"
    │                       │       │
    │                       │       └──→ tool_executor(agent_chat) → AgentChatGraph
    │                       │
    │                       └── task_plan.primary_task = "multi_chapter_write"
    │                               │
    │                               └──→ agent loop:
    │                                   retrieve_context → build_evidence_pack → write_chapter
    │                                   → review_and_coordinate → patch_safety → build_file_action
    │
    ├── /generate?mode=continue ──→ ContinueWritingGraph (直接)
    ├── /rewrite                  ──→ RewriteGraph (直接)
    ├── /planning/expand          ──→ PlanningWorkflowGraph (直接)
    ├── /planning/reconcile       ──→ PlanningWorkflowGraph (直接)
    └── /check-consistency        ──→ ConsistencyCheckGraph (直接)
```
