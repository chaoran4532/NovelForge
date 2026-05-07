# NovelForge 实现状态与路线图

本文档是当前开发进度的主索引。架构原则和长期完整设计见 [Architecture design.md](Architecture%20design.md)，接口细节见 [API.md](API.md)，本地运行和开发指南见 [DEVELOPMENT.md](DEVELOPMENT.md)。

## 当前结论

架构文档中的步骤 6：

```text
ChromaDB 向量检索跑通
```

当前已经完成端到端 MVP 闭环。

已落地内容：

- 后端配置：`NOVEL_FORGE_INDEX_DB_PATH`、`NOVEL_FORGE_CHROMA_PATH`、`NOVEL_FORGE_CHROMA_COLLECTION`、`NOVEL_FORGE_EMBEDDING_API_KEY`、`NOVEL_FORGE_EMBEDDING_BASE_URL`、`NOVEL_FORGE_EMBEDDING_MODEL`。
- `/health` 返回当前 SQLite 索引库路径、Chroma 路径和 embedding model。
- `/sync/plan`：计算文件 hash diff、删除/跳过/待索引统计和预估 chunk/entity/mention/planning_asset 数量。
- `/sync/apply`：事务内写入 SQLite 派生索引，并维护 FTS5 chunk 索引；配置 embedding key 后同步 ChromaDB chunk embeddings。
- SQLite 表：`files`、`chunks`、`entities`、`mentions`、`planning_assets`、`planning_edges`、`chunks_fts`、`schema_meta`。
- Markdown parser：简单 frontmatter、heading/段落 chunking、wikilink、规划资产 metadata。
- Planning edges：支持规划正文 `[[wikilink]]` 实体边、可选 `parents` / `related_plotlines` 和保守基础层级推断。
- `/retrieve/planning-context`：按当前文件、asset id 或卷/章/场景编号返回 seed assets、上游 assets 和 edges。
- `/search_fts`：按关键词执行 SQLite FTS5/BM25 检索，返回 chunk、路径、行号、snippet、score 和 matched entities。
- `/search_vector`：按语义执行 ChromaDB 向量检索，返回 chunk、路径、行号、distance、score、metadata 和 matched entities。
- 中文关键词：同步时生成 2/3 字 n-gram 增强 token，可命中 `秘火`、`玄铁令` 等连续中文短词。
- 插件命令：`NovelForge: Sync SQLite Index`。
- Chat 面板工具栏入口：数据库按钮。
- 插件 dirty 队列：监听 create/modify/delete/rename 和 metadata cache changed。
- 项目初始化和 Agent 工具写入成功后，相关 Markdown 文件会进入 dirty 队列。

实现路径为插件端收集 Markdown 文件内容和 hash，调用 `/sync/plan` 后再调用 `/sync/apply`。后端在同步后维护 chunks/entities/mentions/planning_assets/planning_edges/chunks_fts，并在配置 embedding provider 后维护 ChromaDB 向量索引；规划上下文通过 `/retrieve/planning-context` 调试检索，关键词召回通过 `/search_fts` 调试检索，语义召回通过 `/search_vector` 调试检索。后端只写派生索引，不直接写 Obsidian vault。

## 已完成垂直切片

- `plugin/`：Obsidian 插件入口、设置页、状态栏、Agent Chat 视图。
- `server/`：FastAPI 本地服务，使用 OpenAI-compatible provider。
- `/health`：服务健康检查。
- `/agent/chat`：Agent Chat 主入口，返回回复、actions、warnings、trace。
- `/generate`、`/rewrite`：旧版续写和改写命令。
- `/trace/get`：读取 JSON trace。
- `/sync/plan`、`/sync/apply`：SQLite 基础索引同步。
- `/retrieve/planning-context`：规划资产上游上下文检索。
- `/search_fts`：SQLite FTS5 关键词检索。
- `/search_vector`：ChromaDB 向量检索。
- Agent Chat 上下文：当前文件、选区、附近正文、vault 文件列表、显式 `@file` 文件全文。
- 写入授权：`Write`、`Edit`、`CreateFolder`、`Delete` 工具卡片。
- 项目初始化：Markdown 规划骨架和模板。
- SQLite 基础索引：files、chunks、wikilink entities、mentions、frontmatter planning_assets、wikilink-driven planning_edges、chunks_fts。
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
| `chunks_fts` | 已实现，schema version 3 |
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

## 当前限制

- 项目初始化模板是固定内置版本，还不能按题材、篇幅、写法偏好动态生成。
- 初始化 actions 由插件端生成并直接执行，不会写入后端 trace。
- SQLite 是派生索引，Markdown 仍是主事实源。
- Entity indexing 当前主要来自 wikilink 和实体类 `nf_type` 文件，不做 LLM 抽取或复杂消歧。
- Planning edge indexing 当前优先使用规划文件正文 `[[ ]]`，frontmatter 只作为可选增强，不做 LLM 推断。
- 卷/章/场景/beat 编号当前支持 frontmatter 显式值和路径/标题常见模式兜底。
- `related_entities` 不作为普通用户需要维护的默认入口。
- 正文 chunk 与章节目标 / beat 的关联仍需要最低限度 `nf_type: draft_chunk`；完全普通正文的自动定位留到后续 Agent/RAG 阶段。
- FTS5 和 ChromaDB 已可调试检索，但尚未接入 Agent Chat、Hybrid RAG、rerank 或 context packing。
- 暂无 GraphRAG。
- `/agent/chat` 仍是一次性 HTTP JSON 响应，不是真流式。
- Agent JSON 仍依赖模型遵守协议；当前通过较高输出预算降低截断风险。
- Agent Chat 的 diff 是轻量预览，不是完整三路 merge。
- 会话授权只保存在插件内存中。

## 下一阶段优先级

1. Hybrid RAG、rerank 和 context packing。
2. Proposal 机制：新实体、新事实、新关系先进入待确认。
3. Continue Writing workflow 与 Planning Reviewer。

## 验证记录

最近一次本地验证：

```bash
cd server && uv run pytest
cd plugin && npm run build
```

结果：

- 后端测试：`31 passed`。
- 插件构建：TypeScript 检查和 esbuild production build 成功。
