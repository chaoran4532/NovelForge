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

    subgraph Orchestrator["SystemGraph"]
        intake["intake<br/>接收请求，规则优先识别明确意图"]
        planner["planner<br/>仅在歧义请求中用 LLM 抽取 task_plan"]
        risk_gate["risk gate<br/>根据 risk_level + 任务类型<br/>确定 required_reviewers"]
        retrieve["retrieve<br/>ContextPolicy<br/>EvidencePack"]
        route["route<br/>分发到受控子 Graph"]
    end

    subgraph SubGraphs["受控子 Graph"]
        continue_w["ContinueWritingGraph<br/>续写正文"]
        planning["PlanningWorkflowGraph<br/>规划扩展 / 反向对齐"]
        agent_chat["AgentChatGraph<br/>自由对话 + 文件操作"]
        writing_orch["AgentOrchestratorGraph<br/>过渡期多章节写作委托"]
        consistency["ConsistencyCheckGraph<br/>事实一致性检查"]
        rewrite["RewriteGraph<br/>选区改写"]
    end

    subgraph Infrastructure["基础设施"]
        policy["ContextPolicy<br/>HybridRetriever + summaries + KG signals<br/>EvidencePackBuilder"]
        hybrid["HybridRetriever<br/>Entity Linking + Planning + Graph<br/>+ FTS/BM25 + Vector"]
        sqlite[("SQLite<br/>Entities / Chunks<br/>Planning Assets / Edges<br/>Chapter Summaries")]
        chroma[("ChromaDB<br/>Vector Index")]
        trace[("Trace Store<br/>JSON traces")]
        provider["LLM Provider<br/>OpenAI-compatible API"]
    end

    chat --> intake
    slash -->|"作为普通消息进入规则优先 intake"| intake
    api --> continue_w
    api --> rewrite
    api --> planning
    api --> consistency

    intake -->|"明确命令"| risk_gate
    intake -->|"歧义自然语言"| planner --> risk_gate
    risk_gate --> retrieve --> route
    route -->|"continue_current_file"| continue_w
    route -->|"planning_expand / planning_reconcile"| planning
    route -->|"general_agent_chat"| agent_chat
    route -->|"multi_chapter_write"| writing_orch
    route -->|"consistency_check"| consistency
    route -->|"rewrite"| rewrite

    continue_w --> policy
    planning --> policy
    agent_chat --> policy
    writing_orch --> policy
    consistency --> policy
    policy --> hybrid
    policy --> sqlite
    hybrid --> sqlite
    hybrid --> chroma

    continue_w --> provider
    planning --> provider
    agent_chat --> provider
    writing_orch --> provider
    consistency --> provider
    rewrite --> provider

    continue_w --> trace
    planning --> trace
    agent_chat --> trace
    writing_orch --> trace
    consistency --> trace
    rewrite --> trace
```

## SystemGraph

```
intake → [planner?] → risk_gate → retrieve → route → 子 Graph → response_builder → save_trace
                                   ↓ 所有节点 → error_response → END
```

| 步骤 | 说明 |
|------|------|
| `intake` | 接收请求，规则优先识别 slash、多章节、跳章、缺少当前文件等明确场景；歧义请求才进入 planner |
| `planner` | LLM 输出 `task_plan`（或兼容 `target_workflow`），只用于自然语言歧义和参数抽取 |
| `risk_gate` | 非 LLM 节点，根据 risk_level + 任务类型补充 required_reviewers / write_mode |
| `retrieve` | 调用 ContextPolicy，复用 HybridRetriever，并打包 EvidencePack |
| `route` | 将请求分发到 ContinueWritingGraph / PlanningWorkflowGraph / AgentChatGraph / RewriteGraph / ConsistencyCheckGraph；多章节写作过渡期委托 AgentOrchestratorGraph |
| `response_builder` | 组装最终 AgentChatResponse |
| `save_trace` | 持久化 trace |

**primary_task**：`planning_expand` / `planning_reconcile` / `continue_current_file` / `general_agent_chat` / `multi_chapter_write` / `rewrite` / `consistency_check` / `clarify_or_unsupported`

**ContextPolicy / EvidencePack**：所有消费 RAG / 规划上下文的子图都通过 ContextPolicy 请求上下文。第一版仍复用 HybridRetriever，但会把 retrieval context、章节 frontmatter summary、当前正文和现有 KG signals fan-in 到强 schema EvidencePack。Prompt 消费 EvidencePack 分区文本；主响应继续返回兼容 `retrieval_context`，完整 EvidencePack 写入 trace。

**过渡期多章节写作**：`multi_chapter_write` 暂时委托现有 `AgentOrchestratorGraph`，保留逐章 `retrieve_context → build_evidence_pack → write_chapter → review_and_coordinate → patch_safety → build_file_action` 能力。后续 Phase 3 会统一为 `WritingGraph`。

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
    ├── /agent/chat ──→ SystemGraph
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
    │                       ├── task_plan.primary_task = "consistency_check"
    │                       │       │
    │                       │       └──→ ConsistencyCheckGraph
    │                       │
    │                       └── task_plan.primary_task = "multi_chapter_write"
    │                               │
    │                               └──→ AgentOrchestratorGraph (过渡期委托):
    │                                   retrieve_context → build_evidence_pack → write_chapter
    │                                   → review_and_coordinate → patch_safety → build_file_action
    │
    ├── /generate?mode=continue ──→ ContinueWritingGraph (直接)
    ├── /rewrite                  ──→ RewriteGraph (直接)
    ├── /planning/expand          ──→ PlanningWorkflowGraph (直接)
    ├── /planning/reconcile       ──→ PlanningWorkflowGraph (直接)
    └── /check-consistency        ──→ ConsistencyCheckGraph (直接)
```
