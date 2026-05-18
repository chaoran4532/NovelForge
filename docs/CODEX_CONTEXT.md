# NovelForge Codex Context

本文件是给 Codex 的日常短上下文入口，用来快速理解 NovelForge 的当前状态、关键约束、文档入口和下一阶段任务。除非正在做重大架构决策，日常开发优先读取本文件，再按需要跳转到对应文档或源码。

## 文档地图

- `docs/CODEX_CONTEXT.md`：Codex 默认第一入口。提供当前阶段、核心不变量、关键代码入口和验证命令。
- `docs/IMPLEMENTATION_PLAN.md`：当前实现状态事实源。记录已完成阶段、验收对照、当前限制和下一阶段优先级。
- `docs/Architecture design.md`：长期完整架构原典。包含系统愿景、数据模型、RAG、Agent Workflow、Reviewer、Proposal、Trace、风险取舍和完整路线图；除重大架构变更外，不作为日常任务的完整上下文。
- `docs/API.md`：后端接口协议。查看请求/响应结构、插件调用约束、action 语义、sync/retrieve/generate/trace 等 API 行为。
- `docs/DEVELOPMENT.md`：本地开发与启动指南。查看后端启动、插件构建、Obsidian 测试 vault 安装、常用测试流程和环境变量说明。
- `docs/langgraph-workflows.md`：由 LangGraph `draw_mermaid()` 自动生成的当前已实现 workflow Mermaid 图。

## 当前阶段

架构文档中的步骤 11 已完成，并已开始执行 LangGraph 完整实施方案的基础迁移：

```text
Proposal 机制：新实体、新事实、新关系先进入待确认
LangGraph Foundation：SystemGraph 主入口、规划 workflow、Agent Route / Chat、Rewrite、Consistency Check 已接入 StateGraph
```

已完成的主链路：

- `/generate mode=continue` 接入 LangGraph 版 ContinueWritingGraph。
- ContinueWritingGraph 使用 LangGraph `StateGraph` 执行 Request Planner、Retrieve Context、Chapter Intent、Context Composer、Planning Constraints、Rule Stack、Writer、Planning Reviewer、Patch Builder 和 Trace Payload。
- Writer prompt 已注入 Hybrid RAG packed context、chapter runtime contract、planning constraints、planning assets、top hits、当前文件、光标附近正文和用户 prompt。
- Planning Reviewer 已包含确定性检查、规则型 AI 腔检测和同模型轻量 JSON reviewer，并明确检查 chapter_goal、scene_list / scene、scene_beat 偏离和 AI 腔 residue。
- `pass` / `warning` 返回可自动应用的 insert patch；`fail` 或 reviewer JSON 不可解析时返回 `partial_success`，并设置 `patch.auto_apply=false`。
- Trace 已记录 request、retrieval、chapter runtime contract、planning constraints、writer、reviewer、patch 和 final response。
- 正文偏离规划时，`/generate continue` 可返回并持久化 `planning_deviation` proposal suggestion；后端仍不写 vault。
- `/planning/expand` 已支持章节目标拆场景列表、场景列表拆 scene beat，返回待授权 actions。
- `/planning/reconcile` 已支持正文与规划对比，返回规划文件 action 或 `planning_deviation` suggestion。
- `/planning/expand` 与 `/planning/reconcile` 已迁移到 LangGraph `PlanningWorkflowGraph`，对外 API 和响应 schema 保持不变。
- `/agent/chat` 已改为唯一聊天主入口，内部先进入 LangGraph `SystemGraph`。
- `SystemGraph` 作为 Phase 1 顶层入口，先用规则识别 slash、多章节、下一章、跳章和缺少当前文件等明确场景；歧义请求再调用 LLM planner；随后通过 `risk_gate`、RAG 检索和 route 分发到现有子图。
- `multi_chapter_write` 过渡期仍委托 `AgentOrchestratorGraph`，保留逐章 EvidencePack、Writer、并行 reviewer、Coordinator 和 PatchSafety 能力。
- `/agent/route` 保留为兼容和调试接口，内部仍由 LangGraph `AgentRouterGraph` 编排。
- `/agent/chat` 的普通问答子流程仍复用 LangGraph `AgentChatGraph`。
- `/rewrite` 已迁移到 LangGraph `RewriteGraph`；`/generate mode=continue` 仍走 `ContinueWritingGraph`。
- `proposal_suggestions` 已持久化到 SQLite `proposals` 表，并回填 `proposal_id`。
- `/proposals/list`、`/proposals/accept`、`/proposals/reject` 已支持 pending proposal 列表、接纳和拒绝。
- Agent Chat 可解析并持久化 `new_entity`、`new_alias`、`new_fact`、`new_relation`、`planning_asset_update`、`planning_deviation` suggestions。
- Agent Chat 和 `/generate continue` 已消费 Hybrid RAG。
- Agent Chat 主流程不再由插件端分流 slash / route；`/expand scenes`、`/expand beats`、`/reconcile`、`/check`、多章节写作和自然语言规划请求都会作为普通文本发送到 `/agent/chat`，由后端 `SystemGraph` 规则优先识别并路由到对应子图。
- 插件端已新增 `NovelForge Proposals` 面板，用于刷新 pending proposals、授权 accept actions、接受或拒绝。
- Agent Chat 前端已支持用户模式 / 开发模式切换；开发模式会读取 `/trace/get`，可视化展示 SystemGraph workflow trace、request、retrieval、prompt、provider result、response 和原始 trace JSON。

下一阶段优先做多 Agent 重构 Phase 2 / Phase 3，并衔接步骤 12：

```text
ContextPolicy + 强 schema EvidencePack
统一 WritingGraph
吃书检查：Auto Linker、facts 时间线和完整 Consistency Reviewer
```

步骤 12 的目标是在已有 proposal 机制基础上增强事实抽取、事实时间线、自动双链和一致性检查。

## 核心不变量

- Markdown 是主事实源。
- SQLite、FTS5、ChromaDB / FAISS、Graph 都是派生索引。
- 后端不直接写 Obsidian vault。
- 正文写入必须通过 patch 或 action 返回给插件端，由用户授权后应用。
- 高风险变更必须通过 proposal 机制进入待确认状态。
- 新实体、新事实、新关系后续应进入 proposal，不应直接污染正式库。
- Planning assets 来自 Markdown 规划文件，`planning_assets` / `planning_edges` 是可重建索引。
- 缺少章节目标、场景或 beat 时，当前系统不阻断续写，只返回 warnings 并写入 trace。
- 当前 `SystemGraph`、`AgentOrchestratorGraph`、`ContinueWritingGraph`、`PlanningWorkflowGraph`、`ConsistencyCheckGraph`、`AgentRouterGraph`、`AgentChatGraph` 和 `RewriteGraph` 均由 LangGraph `StateGraph` 执行。
- 完整 Project / World / Series / Volume / Arc / Plotline 规划子图仍是后续扩展，不改变现有 API。

## 关键代码入口

插件端：

- `plugin/src/main.ts`：插件入口、命令注册、设置页、续写/改写命令和 patch 应用。
- `plugin/src/chat-view.ts`：Agent Chat 面板、`@file` 上下文、工具卡片渲染、用户模式 RAG debug 展示和开发模式 trace viewer。
- `plugin/src/proposals-view.ts`：待确认 Proposal 面板。
- `plugin/src/project-init.ts`：小说项目初始化骨架和 Markdown 模板。
- `plugin/src/file-ops.ts`：写入工具执行器。
- `plugin/src/authorization.ts`：用户授权弹窗。
- `plugin/src/api.ts`：本地服务 HTTP 客户端。

后端：

- `server/src/novel_forge_server/main.py`：FastAPI 路由和主要 API 接入点。
- `server/src/novel_forge_server/continue_writing.py`：LangGraph 版 ContinueWritingGraph、Planning Reviewer 和 trace payload。
- `server/src/novel_forge_server/workflows/`：公共 LangGraph runtime、SystemGraph、AgentOrchestratorGraph、AgentRouterGraph、AgentChatGraph、ConsistencyCheckGraph 和 RewriteGraph。
- `server/src/novel_forge_server/planning_workflow.py`：LangGraph 版 PlanningWorkflowGraph、规划 prompt、action/proposal 解析。
- `server/scripts/generate_langgraph_mermaid.py`：用 LangGraph 自带 `draw_mermaid()` 刷新 `docs/langgraph-workflows.md`。
- `server/src/novel_forge_server/agent.py`：Agent Chat 请求处理与 JSON action 解析。
- `server/src/novel_forge_server/prompts.py`：生成和 Agent Chat prompt。
- `server/src/novel_forge_server/patches.py`：单操作 patch 生成。
- `server/src/novel_forge_server/trace_store.py`：JSON trace 读写。
- `server/src/novel_forge_server/vector_index.py`：ChromaDB / 向量索引封装。
- `server/src/novel_forge_server/retrieval.py`：Hybrid RAG、rerank 和 context packing。
- `server/src/novel_forge_server/workflows/context_policy.py`：统一 ContextPolicy，复用 HybridRetriever 并聚合章节摘要、KG signals 和 EvidencePack。
- `server/src/novel_forge_server/workflows/evidence_pack.py`：强 schema EvidencePack、EvidenceItem、预算裁剪和 prompt/trace 格式。
- `server/src/novel_forge_server/index_store.py`：SQLite 派生索引、FTS5、proposal 和 planning/entity/chunk 表维护。
- `server/src/novel_forge_server/proposals.py`：Proposal 持久化、列表、接纳 / 拒绝和默认 accept actions。
- `server/src/novel_forge_server/markdown_index.py`：Markdown frontmatter、chunk、wikilink 和 planning asset metadata 解析。

## 当前实现摘要

- Obsidian 插件和 FastAPI 本地服务已跑通。
- 项目初始化骨架和 Markdown 规划模板已跑通。
- SQLite 基础索引已跑通：files、chunks、entities、mentions、planning_assets、planning_edges、chapter_summaries、chunks_fts、proposals。
- FTS5 关键词检索已跑通：`/search_fts`。
- ChromaDB 向量检索已跑通：`/search_vector`。
- Hybrid RAG 已跑通：`/retrieve/context`，并接入 Agent Chat 和 ContinueWritingGraph。
- Trace 查询已跑通：`/trace/get`。
- 插件端 dirty 队列、同步入口、数据库按钮、用户模式 RAG debug panel 和开发模式 trace viewer 已存在。
- Agent Chat 的文件哈希仍保留在请求协议和 action 写入校验中，但不会注入给模型看的 Agent prompt。
- ContinueWritingGraph 已迁移到 LangGraph `StateGraph`，并提取 `chapter_intent`、`context_package`、`rule_stack` 和 `planning_constraints`，让章节目标、场景/beat、AI 腔规则和上下文选择直接约束 Writer / Reviewer。
- `/generate continue` 已有 `proposal_suggestions` 入口，用于记录正文偏离规划的 `planning_deviation` 建议并持久化为 pending proposal。
- 规划 workflow 已跑通并迁移到 LangGraph：`/planning/expand`、`/planning/reconcile` 保留兼容，Agent Chat 主流程通过 SystemGraph 路由到规划子图。
- 单一对话入口已跑通并迁移到 LangGraph：`/agent/chat` 进入 `SystemGraph`，可选择 planning expand、planning reconcile、continue current file、普通 Agent Chat、rewrite、consistency check、多章节写作委托或澄清降级。
- `/agent/route` 保留兼容和调试用途，不再是插件聊天主流程的前置分流。
- Phase 2 第一版已落地：SystemGraph、普通 Agent Chat、ContinueWritingGraph、PlanningWorkflowGraph、ConsistencyCheckGraph 和多章节写作都通过 ContextPolicy 获取上下文；prompt 消费强 schema EvidencePack，主响应仍保留兼容 `retrieval_context`。
- 章节 frontmatter `summary` 已进入独立派生索引 `chapter_summaries`，作为 soft evidence 参与 EvidencePack；现有 entity / mention / wikilink / planning_edges 作为 KG signals 进入 hint evidence。
- Agent Chat SystemGraph、过渡期 Orchestrator、多章节写作、普通 Agent Chat 子图、Consistency Check 和 Rewrite 已迁移到 LangGraph，trace 中包含统一 `runner.engine=langgraph`、graph 名称和 stages。
- Proposal 最小闭环已跑通：自动入库、列表、接纳、拒绝和插件 Proposal 面板。
- `Obsidian_test` 已扩展为较完整的《长夜》测试小说样例，包含项目主页、世界观、人物、势力、地点、情节线、1-4 章规划与正文摘要；同步后一个文件可能产生多个 chunks，相关回归测试不再假设一文件一 chunk。

## 当前限制

- Entity indexing 主要来自 wikilink 和实体类 `nf_type` 文件，暂不做 LLM 抽取或复杂消歧。
- Planning edge indexing 优先使用规划文件正文 `[[ ]]`、可选 frontmatter 和保守层级推断，暂不做 LLM 推断边。
- 正文 chunk 与章节目标 / beat 的关联仍依赖最低限度 metadata 或路径/标题推断。
- Planning Reviewer 是轻量审阅，不等同完整 Consistency Reviewer。
- Proposal 机制已是最小闭环，但编辑后接受、合并到已有实体和复杂冲突合并 UI 尚未实现。
- Auto Linker、facts 时间线和完整 Consistency Reviewer 尚未实现。
- `/agent/chat` 仍是一次性 HTTP JSON 响应，不是真流式。
- 开发模式第一版不是实时流式，只展示请求完成后已经保存的 workflow trace；`/agent/route` trace 仅在直接调试该兼容接口时出现。
- Agent JSON 仍依赖模型遵守协议。
- Agent Chat 的 diff 是轻量预览，不是完整三路 merge。
- 完整 ProjectInit / World / Series / Volume / Arc / Plotline / Chapter / Scene / Beat 独立规划子图尚未实现；当前仍由 PlanningWorkflowGraph 的 expand / reconcile 和 Agent Chat 承载。

## 下一步开发默认方向

优先围绕多 Agent 重构 Phase 2 / Phase 3 与步骤 12 实现：

- Phase 3：统一 `WritingGraph`，把当前章节续写和多章节写作合并到同一写作图。
- 增加事实抽取、事实时间线、Auto Linker，并在完整 Consistency Reviewer 中把冲突事实转入 proposal。
- 拆分真实并行 retriever fan-out，并在开发模式 trace 中展示各路召回和 EvidencePack budget。

## 常用验证命令

后端测试：

```bash
cd server && uv run pytest
```

刷新 LangGraph Mermaid 图：

```bash
cd server && uv run python scripts/generate_langgraph_mermaid.py
```

插件构建：

```bash
cd plugin && npm run build
```

常用本地启动：

```bash
cd server && uv run uvicorn novel_forge_server.main:app --reload --host 127.0.0.1 --port 8765
```

## 更新规则
- 代码完成后，在Obsidian_test文件夹下进行测试样例的生成和测试。
- 每完成一个阶段，更新本文件的“当前阶段”和“当前实现摘要”。
- 详细进度、验收对照和测试记录继续写入 `docs/IMPLEMENTATION_PLAN.md`。
- API 行为变化写入 `docs/API.md`。
- 启动、安装、环境变量或验证流程变化写入 `docs/DEVELOPMENT.md`。
- 长期架构原则或路线图发生实质变化时，才更新 `docs/Architecture design.md`。
