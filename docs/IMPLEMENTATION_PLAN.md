# NovelForge 实现状态与路线图

本文档是当前开发进度的主索引。架构原则和长期完整设计见 [Architecture design.md](Architecture%20design.md)，接口细节见 [API.md](API.md)，本地运行和开发指南见 [DEVELOPMENT.md](DEVELOPMENT.md)。

## 当前结论

架构文档中的步骤 11 与 LangGraph Foundation 迁移：

```text
Proposal 机制：新实体、新事实、新关系先进入待确认
LangGraph Foundation：统一内部 runtime，并迁移 Agent Orchestrator、planning、agent route/chat、rewrite 编排
```

当前已经完成 Proposal 机制最小闭环，并把 `/agent/chat` 改为单一对话主入口。插件聊天主流程只把用户文本发给 `/agent/chat`；后端 Phase 1 已切换为 `SystemGraph` 顶层入口，由规则优先 intake、LLM planner（仅处理歧义）、risk_gate、retrieve 和 route 分发到现有子图。多章节写作在过渡期继续委托 `AgentOrchestratorGraph` 的受控 `plan → tool → observe` 循环，旧 `/agent/route`、`/planning/expand`、`/planning/reconcile` 接口继续保留兼容和调试能力。

已落地内容：

- 后端配置：`NOVEL_FORGE_INDEX_DB_PATH`、`NOVEL_FORGE_CHROMA_PATH`、`NOVEL_FORGE_CHROMA_COLLECTION`、`NOVEL_FORGE_EMBEDDING_API_KEY`、`NOVEL_FORGE_EMBEDDING_BASE_URL`、`NOVEL_FORGE_EMBEDDING_MODEL`。
- `/health` 返回当前 SQLite 索引库路径、Chroma 路径和 embedding model。
- `/sync/plan`：计算文件 hash diff、删除/跳过/待索引统计和预估 chunk/entity/mention/planning_asset 数量。
- `/sync/apply`：事务内写入 SQLite 派生索引，并维护 FTS5 chunk 索引；配置 embedding key 后同步 ChromaDB chunk embeddings。
- SQLite 表：`files`、`chunks`、`entities`、`mentions`、`planning_assets`、`planning_edges`、`chunks_fts`、`proposals`、`schema_meta`。
- Markdown parser：简单 frontmatter、heading/段落 chunking、wikilink、规划资产 metadata。
- Planning edges：支持规划正文 `[[wikilink]]` 实体边、可选 `parents` / `related_plotlines` 和保守基础层级推断。
- `/retrieve/planning-context`：按当前文件、asset id 或卷/章/场景编号返回 seed assets、上游 assets 和 edges。
- `/search_fts`：按关键词执行 SQLite FTS5/BM25 检索，返回 chunk、路径、行号、snippet、score 和 matched entities。
- `/search_vector`：按语义执行 ChromaDB 向量检索，返回 chunk、路径、行号、distance、score、metadata 和 matched entities。
- `/retrieve/context`：Hybrid RAG 调试接口，组合 Planning Asset、graph、FTS5/BM25 和 ChromaDB 向量召回，返回 packed context、hits、sections、planning assets 和 warnings。
- `/agent/chat`：LangGraph `SystemGraph` 版单一对话入口，内部通过规则优先路由、risk_gate 和子图分发调用 planning expand、planning reconcile、continue current file、普通 Agent Chat、rewrite、consistency check；多章节写作过渡期委托 `AgentOrchestratorGraph`。
- `/agent/route`：LangGraph `AgentRouterGraph` 版轻量 Request Planner，保留为兼容和调试接口。
- `AgentChatGraph`：作为 Orchestrator 的普通聊天子图，每轮自动注入 Hybrid RAG packed context，并在 trace 中保存 retrieval context 和 prompt。
- `/planning/expand`：LangGraph `PlanningWorkflowGraph` 版规划扩展 workflow，支持 `chapter_to_scene_list` 和 `scene_list_to_beats`，返回待授权 `AgentFileAction`。
- `/planning/reconcile`：LangGraph `PlanningWorkflowGraph` 版规划 reconcile workflow，对比正文与上游规划，返回规划文件 action 或 `planning_deviation` suggestion。
- `/generate mode=continue`：已接入 LangGraph 版 ContinueWritingGraph，执行 Request Planner、Retrieve Context、Chapter Intent、Context Composer、Planning Constraints、Rule Stack、Writer、Planning Reviewer、Patch Builder 和 Trace Payload。
- `/rewrite`：已接入 LangGraph `RewriteGraph`，保持原 `GenerationResponse` 与 patch 行为。
- Planning Constraints：从 Hybrid RAG 的 planning assets 和 top hits 中提取章节目标、场景列表、scene beat 等结构化约束，并单独注入 Writer / Planning Reviewer prompt。
- Chapter Runtime Contract：续写前生成 `chapter_intent`、`context_package` 和 `rule_stack`，将本章目标、选入上下文、硬规则、规划规则和文风规则同时注入 Writer / Reviewer，并写入 trace。
- AI 腔质量闸：新增规则型检测，覆盖段落等长、模糊套话、公式化转折、连续同构句、报告式总结和高疲劳词；第一版只作为 warning / info，不阻止 patch 授权。
- Planning Reviewer：确定性检查 + AI 腔检测 + 同模型轻量 JSON reviewer；`warning` 保持 `patch.auto_apply=true`，`fail` 或非法 JSON 返回 `partial_success` 且 `patch.auto_apply=false`。
- `proposal_suggestions`：已可持久化到 SQLite `proposals` 表，支持 `planning_deviation`、`planning_asset_update`、`new_entity`、`new_alias`、`new_fact`、`new_relation`。
- `/proposals/list`、`/proposals/accept`、`/proposals/reject`：待确认 proposal 列表、接纳和拒绝接口；accept 不直接写 vault。
- 中文关键词：同步时生成 2/3 字 n-gram 增强 token，可命中 `秘火`、`玄铁令` 等连续中文短词。
- 插件命令：`NovelForge: Sync SQLite Index`。
- Chat 面板工具栏入口：数据库按钮。
- Agent Chat 统一入口：插件不再前端分流 slash / route；`/expand scenes`、`/expand beats`、`/reconcile` 和自然语言规划请求都交给后端 Orchestrator 识别。
- Proposal 面板：插件新增 `NovelForge Proposals` view，可刷新 pending proposals、授权执行 accept actions、接受或拒绝。
- 插件 dirty 队列：监听 create/modify/delete/rename 和 metadata cache changed。
- 项目初始化和 Agent 工具写入成功后，相关 Markdown 文件会进入 dirty 队列。

实现路径为插件端收集 Markdown 文件内容和 hash，调用 `/sync/plan` 后再调用 `/sync/apply`。后端在同步后维护 chunks/entities/mentions/planning_assets/planning_edges/chunks_fts，并在配置 embedding provider 后维护 ChromaDB 向量索引；规划上下文通过 `/retrieve/planning-context` 调试检索，关键词召回通过 `/search_fts` 调试检索，语义召回通过 `/search_vector` 调试检索，Hybrid RAG 通过 `/retrieve/context` 组合召回并打包上下文。`/agent/chat` 和 `/generate mode=continue` 已消费 Hybrid RAG；后端只写派生索引、proposal 状态和 trace，不直接写 Obsidian vault。

## 已完成垂直切片

- `plugin/`：Obsidian 插件入口、设置页、状态栏、Agent Chat 视图、用户模式 / 开发模式切换和自然语言规划路由。
- `server/`：FastAPI 本地服务，使用 OpenAI-compatible provider。
- `/health`：服务健康检查。
- `/agent/chat`：Agent Chat 主入口，进入 `SystemGraph`，返回回复、actions、warnings、trace。
- `/agent/route`：兼容和调试用轻量 Request Planner，返回 `agent_chat` / `planning_expand` / `planning_reconcile` / `unsupported`。
- `/proposals/list`、`/proposals/accept`、`/proposals/reject`：Proposal 管理接口。
- `/generate`：continue 路径已接入 ContinueWritingGraph，返回 insert patch、retrieval_context、planning_review 和 trace。
- `/planning/expand`：规划扩展 workflow。
- `/planning/reconcile`：规划 reconcile workflow。
- `/rewrite`：LangGraph `RewriteGraph` 版选区改写命令。
- `/trace/get`：读取 JSON trace。
- `/sync/plan`、`/sync/apply`：SQLite 基础索引同步。
- `/retrieve/planning-context`：规划资产上游上下文检索。
- `/search_fts`：SQLite FTS5 关键词检索。
- `/search_vector`：ChromaDB 向量检索。
- `/retrieve/context`：Hybrid RAG context packing。
- `NovelForge Proposals`：Obsidian 待确认 proposal 面板。
- Agent Chat 上下文：当前文件、选区、附近正文、vault 文件列表、显式 `@file` 文件全文。
- Continue Writing Graph：使用 LangGraph `StateGraph` 编排 Request Planner、Retrieve Context、Writer、Planning Reviewer、Patch Builder、Trace Payload。
- Planning Workflow Graph：使用 LangGraph `StateGraph` 编排 Request Planner、Retrieve Context、Prompt Builder、Provider、Response Parser、Trace Payload。
- SystemGraph：使用 LangGraph `StateGraph` 作为 `/agent/chat` 顶层入口，编排规则优先 intake、planner、risk_gate、RAG 检索、route、子图执行、response builder 和 trace。
- Agent Orchestrator Graph：过渡期保留为多章节写作委托子图，继续逐章检索、生成、审阅并返回 `create_file` / `modify_file` actions。
- Agent Router / Chat Graph：使用 LangGraph `StateGraph` 编排兼容 route 判断，以及普通聊天子图的 RAG 检索、prompt、provider、response parser 和 trace。
- Rewrite Graph：使用 LangGraph `StateGraph` 编排 prompt、provider、patch builder、response builder 和 trace。
- 写入授权：`Write`、`Edit`、`CreateFolder`、`Delete` 工具卡片。
- Agent Chat 开发模式：基于 `/trace/get` 展示请求完成后的 request、retrieval context、prompt、provider result、response 和 raw trace JSON。
- Agent Chat workflow trace：开发模式展示 `SystemGraph` 主 trace；其中包含 planner、selected workflow、risk_gate、retrieval context、executor trace 和 final response。多章节写作会把委托的 `AgentOrchestratorGraph` agent loop / multi_agent trace 合并到顶层 trace。
- 项目初始化：Markdown 规划骨架和模板。
- SQLite 基础索引：files、chunks、wikilink entities、mentions、frontmatter planning_assets、wikilink-driven planning_edges、chunks_fts、proposals。
- ChromaDB 向量索引：chunk documents、OpenAI-compatible embeddings、SQLite metadata 绑定。
- 基础验证：后端测试和插件构建可通过。

## 步骤 4 验收对照

| 架构目标 | 当前状态 |
| --- | --- |
| 识别 world / outline / arc / plotline / chapter_goal / scene_list / scene_beat | 已实现，`nf_type` + 路径/标题编号兜底 |
| 建立 planning_edges | 已实现，wikilink mention + optional frontmatter + conservative hierarchy |
| 把章节目标、场景、beat 与正文 chunk 关联 | 已实现基础链路：draft_chunk 可连到 scene_beat / scene_list / chapter_goal |
| 支持规划资产调试检索 | 已实现 `/retrieve/planning-context` |
| planning_assets / planning_edges | 已实现 |

## 步骤 5 验收对照

| 架构目标 | 当前状态 |
| --- | --- |
| `chunks_fts` | 已实现，当前 SQLite schema version 4 |
| FTS 同步 | 已实现，upsert/delete 会维护 FTS row，缺失时可重建 |
| BM25 查询 | 已实现 `/search_fts`，返回 `score = -bm25(...)` |
| 按实体名 / 别名 / 原文关键词 / 规划资产标题召回 | 已实现基础召回，wikilink 实体名/别名进入索引 |
| 中文连续短词 | 已实现 2/3 字 n-gram 增强 |
| 检索调试接口 | 已实现 `/search_fts` |

## 步骤 6 验收对照

| 架构目标 | 当前状态 |
| --- | --- |
| chunk embedding | 已实现，默认 `text-embedding-3-small` |
| metadata 绑定 chunk_id | 已实现，包含 chunk/file/planning/entity metadata |
| 按语义召回 | 已实现 `/search_vector` |
| 按 entity_ids / chapter_no 过滤 | 已实现，entity_ids 服务端过滤，标量条件 Chroma where |
| 按 planning_asset_id / asset_type 过滤 | 已实现 |
| chunk upsert / delete | 已实现，`/sync/apply` 变更文件后同步 Chroma |

## 步骤 7 验收对照

| 架构目标 | 当前状态 |
| --- | --- |
| Hybrid RAG 多路召回 | 已实现，Planning Asset + graph + FTS5/BM25 + vector |
| rerank reasons | 已实现，返回可解释 `sources` / `reasons` |
| context packing | 已实现，返回 `packed_context` 和 sections |
| Agent Chat 接入 RAG | 已实现，trace 保存 retrieval context 和 prompt |
| Agent Chat 开发模式 | 已实现，完成 `/agent/chat` 后读取 `/trace/get` 并展示完整 trace |
| 无 embedding 降级 | 已实现，降级到 Planning Asset + FTS + graph |

## 步骤 8 验收对照

| 架构目标 | 当前状态 |
| --- | --- |
| `/generate continue` 接入 ContinueWritingGraph | 已实现，使用 LangGraph `StateGraph` 执行 |
| Writer prompt 注入 RAG / planning context | 已实现，包含 packed context、chapter runtime contract、planning constraints、planning assets、top hits、当前文件和附近正文 |
| Planning Reviewer | 已实现，确定性检查 + AI 腔检测 + 同模型 JSON reviewer |
| `pass` / `warning` / `fail` 行为 | 已实现，fail 或非法 JSON 返回 `partial_success` 且禁用 auto apply |
| trace 可审计 | 已实现，记录 LangGraph runner、request、retrieval、chapter runtime contract、writer、reviewer、patch、final response |
| Obsidian_test 覆盖 | 已实现，测试同步样例库并断言 trace 中包含 planning evidence、Hybrid RAG context、AI 腔 findings 和 reviewer 结果 |
| Obsidian_test 样例库 | 已扩展为较完整的《长夜》小说样例，包含项目主页、世界观、人物、势力、地点、情节线、1-4 章规划与正文摘要；FTS / vector 测试不再假设一文件只产生一个 chunk |

## 步骤 9 验收对照

| 架构目标 | 当前状态 |
| --- | --- |
| 章节目标 / 场景 / beat 直接约束正文生成 | 已实现，ContinueWritingGraph 提取 `planning_constraints` 并注入 Writer prompt |
| Planning Reviewer 检查段落是否偏离规划 | 已实现，Reviewer prompt 明确检查 chapter_goal、scene_list / scene 和 scene_beat |
| trace 记录上游规划证据 | 已实现，trace 记录 retrieval response、`chapter_intent`、`context_package`、`rule_stack`、`planning_constraints`、reviewer prompt 和 planning review |
| 正文偏离规划 warning / proposal 入口 | 已实现，`planning_deviation` suggestion 现在会进入步骤 11 的 pending proposal 存储 |
| Obsidian_test 覆盖 | 已实现，样例 beat 包含偏离约束，并有集成测试断言 planning constraints 与 proposal suggestion |

## 步骤 10 验收对照

| 架构目标 | 当前状态 |
| --- | --- |
| `/planning/expand` | 已实现最小闭环，支持章节目标拆场景列表、场景列表拆 scene beat |
| `/planning/reconcile` | 已实现最小闭环，支持正文与规划对比后返回规划 action 或 `planning_deviation` suggestion |
| PlanningWorkflowGraph | 已实现，`/planning/expand` 与 `/planning/reconcile` 内部迁移到 LangGraph `StateGraph` |
| 规划资产 Markdown patch/action | 已实现，返回 `AgentFileAction`，由插件授权后写入 |
| Agent Chat 触发规划 workflow | 已实现，插件统一调用 `/agent/chat`，由 `SystemGraph` 规则优先识别 slash 文本或自然语言并路由到规划子图 |
| trace 可审计 | 已实现，记录 LangGraph runner、request、retrieval context、prompt、provider result 和 response |
| Obsidian_test 覆盖 | 已实现，测试同步样例库后调用 `/planning/reconcile` 并断言规划 action 与 trace |

## 步骤 11 验收对照

| 架构目标 | 当前状态 |
| --- | --- |
| proposal 持久化 | 已实现 SQLite `proposals` 表，保存类型、状态、payload、证据、accept actions 和来源 trace |
| `/proposals/list` | 已实现，支持 status 和 proposal_type 过滤，默认 pending |
| `/proposals/accept` / `/proposals/reject` | 已实现，只更新 proposal 状态，不直接写 vault |
| 自动入库 | 已实现，`/generate continue`、`/planning/*`、`/agent/chat` 的合法 proposal suggestions 会入库并回填 `proposal_id` |
| 新实体 accept action | 已实现，`new_entity` 可生成默认 Markdown `create_file` action；其他类型没有安全 action 时提示手动处理 |
| Obsidian proposal 面板 | 已实现最小视图，可刷新 pending、授权执行 accept actions、接受或拒绝 |
| Obsidian_test 覆盖 | 已实现，Phase 11 样例验证新实体 proposal 来自样例库上下文并生成 accept action |

## 单一对话入口 SystemGraph 验收对照

| 架构目标 | 当前状态 |
| --- | --- |
| 单一聊天主入口 | 已实现，插件聊天主流程只调用 `/agent/chat` |
| SystemGraph | 已实现，`/agent/chat` 内部进入 LangGraph `StateGraph` 顶层入口 |
| 规则优先 intake | 已实现，slash、多章节、下一章、跳章和缺少当前文件等明确场景先由规则处理 |
| 受控 Planner | 已实现，用 LLM 输出 `target_workflow`、`planning_mode`、`user_prompt`、`summary`、`confidence`、`warnings`，仅用于规则无法明确的自然语言请求 |
| risk_gate | 已实现，按任务类型和风险补充 `required_reviewers`、`write_mode` 和风险等级，并进入 trace |
| 子图 / 工具执行 | 已实现 `planning_expand`、`planning_reconcile`、`continue_current_file`、`general_agent_chat`、`rewrite`、`consistency_check`、`multi_chapter_write`、`clarify_or_unsupported` |
| 多章节写作委托 | 已实现，`multi_chapter_write` 过渡期委托 `AgentOrchestratorGraph`，保留 agent loop 和并行 reviewer 能力 |
| slash 文本兼容 | 已实现，`/expand scenes`、`/expand beats`、`/reconcile`、`/check` 作为普通文本由后端规则优先识别 |
| 自然语言触发规划 | 已实现，可路由到 `chapter_to_scene_list`、`scene_list_to_beats` 和 `planning_reconcile` |
| 安全降级 | 已实现，低置信、非法 JSON 或缺少当前文件时降级到普通聊天或澄清消息 |
| trace 可审计 | 已实现，SystemGraph trace 保存 planner、selected workflow、risk_gate、retrieval context、executor trace 和 final response；多章节写作合并 agent_loop / multi_agent trace |
| 兼容接口 | 已保留 `/agent/route`、`/planning/expand`、`/planning/reconcile` 用于调试、测试和旧调用方 |

## 多 Agent 重构迁移路线

| Phase | 目标 | 当前状态 |
| --- | --- | --- |
| Phase 0 | 架构决策文档基线 | 已启动，本文件、系统概览和架构原典记录本轮 ADR |
| Phase 1 | `SystemGraph` 接管 `/agent/chat`，规则优先路由 + risk_gate | 已完成第一版，复用现有子图，多章节写作委托 `AgentOrchestratorGraph` |
| Phase 2 | ContextPolicy + 强 schema EvidencePack，检索 fan-out / fan-in | 已完成第一版：复用 HybridRetriever，补充 chapter_summaries 和 KG signals，prompt 消费 EvidencePack，响应保持兼容 |
| Phase 3 | 统一 `WritingGraph`，单章/多章节共用写作流程 | 待实现 |
| Phase 4 | Reviewer 分层：写作内审 + 独立深度审校 | 待实现 |
| Phase 5 | KG v1：confirmed structured memory + proposal 驱动写入 | 待实现 |
| Phase 6 | 可解释 UI 与 KG 实体详情/证据面板 | 待实现 |

## 当前限制

- 项目初始化模板是固定内置版本，还不能按题材、篇幅、写法偏好动态生成。
- 初始化 actions 由插件端生成并直接执行，不会写入后端 trace。
- SQLite 是派生索引，Markdown 仍是主事实源。
- Entity indexing 当前主要来自 wikilink 和实体类 `nf_type` 文件，不做 LLM 抽取或复杂消歧。
- Planning edge indexing 当前优先使用规划文件正文 `[[ ]]`，frontmatter 只作为可选增强，不做 LLM 推断。
- 卷/章/场景/beat 编号当前支持 frontmatter 显式值和路径/标题常见模式兜底。
- `related_entities` 不作为普通用户需要维护的默认入口。
- 正文 chunk 与章节目标 / beat 的关联仍需要最低限度 `nf_type: draft_chunk`；完全普通正文的自动定位留到后续 Agent/RAG 阶段。
- 暂无完整 GraphRAG。
- `/agent/chat` 仍是一次性 HTTP JSON 响应，不是真流式。
- Agent Chat 开发模式不是实时流式执行视图，只显示请求完成后保存的 SystemGraph workflow trace；兼容 `/agent/route` 的 trace 仅在直接调用该接口时出现。
- Agent JSON 仍依赖模型遵守协议；当前通过较高输出预算降低截断风险。
- Agent Chat 的 diff 是轻量预览，不是完整三路 merge。
- LangGraph 当前已接入 SystemGraph、AgentOrchestratorGraph、ContinueWritingGraph、PlanningWorkflowGraph、ConsistencyCheckGraph、AgentRouterGraph、AgentChatGraph 和 RewriteGraph；后续完整 Project / World / Series / Volume / Arc / Plotline 独立子图仍未实现。
- Planning Reviewer 是轻量审阅，不等同完整 Consistency Reviewer。
- 缺少章节目标 / 场景 / beat 时不阻断续写，只返回 warnings 并进入 trace。
- Proposal 机制已实现最小闭环，但“编辑后接受”“合并到已有实体”和复杂冲突合并 UI 尚未实现。
- Auto Linker、facts 时间线和完整 Consistency Reviewer 仍未实现。
- 会话授权只保存在插件内存中。

## 下一阶段优先级

1. Phase 3：统一 `WritingGraph`，把当前章节续写和多章节写作合并到同一写作图。
2. Auto Linker、facts 时间线、KG proposal 和完整 Consistency Reviewer。
3. 拆分真实并行 retriever fan-out，并让开发模式 trace 展示各路召回预算。

## 验证记录

最近一次本地验证：

```bash
cd server && uv run pytest
cd plugin && npm run build
```

结果：
`cd server && uv run pytest` 最近一次通过：84 collected，83 passed，1 skipped。

- 后端测试：`76 passed, 1 skipped`。
- 插件构建：TypeScript 检查和 esbuild production build 成功。
