# NovelForge API

本地服务是模型调用、prompt 构造、JSON 解析和 trace 记录层。它不会直接写入 Obsidian vault；所有文件变更都返回给插件端，由用户授权后通过 Obsidian API 应用。

默认地址：

```text
http://127.0.0.1:8765
```

如果设置了 `NOVEL_FORGE_API_KEY`，插件请求需要携带相同的本地服务密钥。

## `GET /health`

返回服务状态、模型配置摘要、trace 目录、SQLite 索引库路径和 API key 配置状态。

用途：

- 插件状态栏健康检查。
- 本地启动后确认服务可用。

## `POST /agent/chat`

当前主要 Agent 入口。Obsidian 命令：

```text
NovelForge: Open Agent Chat
```

插件聊天主流程只调用这个接口。后端内部先进入 LangGraph `SystemGraph`，由规则优先 intake 识别明确 slash、多章节、下一章、跳章、缺少当前文件和检查类请求；歧义自然语言再进入 LLM planner 抽取 `task_plan`。随后 `risk_gate` 补充风险等级和 reviewer 要求，并由 route 分发到 planning expand、planning reconcile、continue current file、普通 Agent Chat、rewrite、consistency check 或澄清降级子流程。`multi_chapter_write` 在过渡期委托现有 `AgentOrchestratorGraph`。

### 请求

```json
{
  "request_id": "uuid",
  "conversation_id": "uuid-or-null",
  "messages": [
    {
      "role": "user",
      "content": "@设定.md 根据设定和当前章节，生成下一章。"
    }
  ],
  "current_file": "正文/第一章.md",
  "active_file_hash": "sha256...",
  "context_files": [
    {
      "path": "正文/第一章.md",
      "content": "当前文件全文",
      "content_hash": "sha256...",
      "reason": "active"
    }
  ],
  "known_context_files": [
    {
      "path": "上轮已读.md",
      "content_hash": "sha256..."
    }
  ],
  "selection": "当前选区，可为空",
  "nearby_text": "光标附近正文",
  "vault_files": [
    "正文/第一章.md",
    "设定.md"
  ],
  "max_output_tokens": 6000
}
```

`context_files` 会包含当前工作文件和显式 `@file` 引用的文件全文。`active_file_hash`、`content_hash` 和 `known_context_files.content_hash` 只用于后端解析 action 后补齐 `base_content_hash`，以及插件授权写入时做文件版本校验；这些哈希不会注入给模型看的 Agent prompt。`known_context_files` 当前主要为后续会话记忆扩展预留。

### 多章节写作

当用户要求“连续写两章 / 写两三章 / 写更多章节 / 生成后面几章”时，SystemGraph 会选择 `multi_chapter_write`，并在过渡期委托 AgentOrchestratorGraph 内部循环逐章执行 `retrieve_context → build_evidence_pack → write_chapter → review_and_coordinate → patch_safety → build_file_action`。用户未明确数量时默认 2 章；用户明确要求时最多 3 章。

`review_and_coordinate` 会并行运行 Continuity / PlanningAlignment / Style 三个 reviewer，并由规则优先的 Coordinator 汇总。Continuity fail 会触发最多一次定向返工，返工后仍 fail 则不生成写入 action；Planning warning/fail 可返回 action + warning/proposal；Style fail/异常默认降级为 warning；PatchSafety fail 绝对不生成 action。

当用户在第 N 章打开时要求“续写/写第 N+1 章”，SystemGraph 会按单章 `multi_chapter_write` 创建下一章文件。若用户要求跳到第 N+2 章或更远章节，或当前文件无法推断章节号，则返回澄清响应，不生成写入 action。“继续写当前章节”仍走 `continue_current_file`，只追加当前文件。

多章节 action 仍使用现有响应字段：

- 新章节文件不存在：返回 `create_file` action。
- 目标章节文件已存在且本次请求提供了全文：返回 `modify_file` action。
- 目标章节文件已存在但没有全文上下文：跳过该章并返回 warning，避免覆盖未知内容。

章节摘要写入正文文件 frontmatter：

```yaml
---
nf_type: "draft_chunk"
volume: "第01卷"
chapter: "第002章"
summary: "本章摘要..."
---
```

### 响应

```json
{
  "status": "success",
  "conversation_id": "uuid",
  "assistant_message": "我准备创建下一章，请在下方授权 Write 操作。",
  "actions": [
    {
      "action_id": "uuid",
      "type": "create_file",
      "target_path": "正文/第二章.md",
      "summary": "生成第二章正文。",
      "risk": "medium",
      "base_content_hash": null,
      "old_text": null,
      "new_text": null,
      "content": "第二章正文全文..."
    }
  ],
  "proposal_suggestions": [
    {
      "proposal_id": 12,
      "proposal_type": "new_entity",
      "target_path": null,
      "summary": "新增功法焚天九转",
      "rationale": "正文中首次出现，需要作者确认。",
      "risk_level": "medium",
      "confidence": 0.74,
      "evidence_refs": ["正文/第二章.md"],
      "payload": {
        "canonical_name": "焚天九转",
        "entity_type": "skill"
      }
    }
  ],
  "warnings": [],
  "trace_id": "uuid",
  "token_usage": {
    "prompt_tokens": 3000,
    "completion_tokens": 4000,
    "total_tokens": 7000
  }
}
```

Agent Chat 可返回 `proposal_suggestions`，用于新实体、新别名、新事实、新关系和高风险规划变更。合法 suggestions 会自动写入 `/proposals/list` 可见的待确认 proposal。若用户请求“继续写当前章节”，SystemGraph 会基于当前文件全文和检索上下文生成追加到文件末尾的 `modify_file` action；缺少当前文件时返回澄清消息，不生成写入 action。若用户请求多章节写作，SystemGraph 会返回多个待授权的 `create_file` / `modify_file` actions。多章节 reviewer 只把长期事实或规划状态变化生成 proposal，普通文风建议只进入 warnings / trace。

`trace_id` 指向本次 Agent Chat 在服务端保存的完整 JSON trace。Obsidian 插件的开发模式会在收到响应后调用 `POST /trace/get`，用它可视化展示 SystemGraph request、planner、selected workflow、risk_gate、ContextPolicy、EvidencePack、RAG 检索、executor trace、最终 response 和错误信息。多章节写作 trace 额外合并委托 Orchestrator 的 `agent_loop` 和 `multi_agent: { version: "writing-v1", chapter_runs: [...] }`，记录 EvidencePack、writer、parallel reviewers、Coordinator、retry 和 PatchSafety；`/agent/chat` 主响应 schema 不变。

## `POST /agent/route`

兼容和调试用轻量 Request Planner。插件聊天主流程不再主动调用该接口；自然语言和 slash 文本都会直接发送到 `/agent/chat`，由 `SystemGraph` 完成规则优先路由和必要的 LLM planner。该接口仍保留给旧调用方、调试面板和测试使用，服务端内部由 LangGraph `AgentRouterGraph` 编排，响应 schema 保持不变。

请求体与 `/agent/chat` 相同，通常使用独立 `request_id`，例如 `原请求-route`。

响应：

```json
{
  "status": "success",
  "route": "planning_expand",
  "planning_mode": "chapter_to_scene_list",
  "user_prompt": "拆成三幕场景",
  "confidence": 0.91,
  "reason": "用户要求把当前章节目标拆成场景列表。",
  "warnings": [],
  "trace_id": "uuid-route",
  "token_usage": {
    "prompt_tokens": 500,
    "completion_tokens": 80,
    "total_tokens": 580
  }
}
```

`route` 可选：

- `agent_chat`：继续走普通 `/agent/chat`。
- `planning_expand`：转发到 `/planning/expand`，必须带 `planning_mode`。
- `planning_reconcile`：转发到 `/planning/reconcile`。
- `unsupported`：当前最小 workflow 不支持，调用方可降级到 `/agent/chat`。

`planning_mode` 可选：

- `chapter_to_scene_list`
- `scene_list_to_beats`

路由器低置信、非法 JSON 或请求失败时，调用方应降级为普通 Agent Chat，不阻断用户请求。直接调试该接口时，route trace 会包含 `runner.engine=langgraph`、graph 名称、prompt、provider result 和 response。

### Action 类型

| 后端 action | 插件工具 | 写入语义 |
| --- | --- | --- |
| `create_file` | `Write` | 写入完整文件；目标存在时会覆盖 |
| `modify_file` | `Edit` | 用 `new_string` 替换唯一匹配的 `old_string` |
| `create_folder` | `CreateFolder` | 创建目录，父目录不存在时递归创建 |
| `delete_file` | `Delete` | 移入 Obsidian vault trash，高风险 |

写入约束：

- 所有文件变更都必须由用户授权。
- 插件支持“本会话始终允许”。当前会话授权 key 为工具级：`create_file → Write`、`modify_file → Edit`、`create_folder → CreateFolder`；`delete_file` 为 `Delete:路径`。
- 因此多章节生成返回多个 `create_file` actions 时，用户允许本会话 `Write` 后，同会话后续 `Write` action 可复用授权。
- vault 路径必须是相对路径，不能以 `/`、`.` 开头，也不能包含 `..`。
- `Edit` 默认要求 `old_string` 只出现一次。
- `Delete` 固定按高风险操作处理。

## 项目初始化

Obsidian 命令：

```text
NovelForge: Initialize Novel Settings
```

当前设定骨架初始化不调用单独 API。插件端本地生成固定设定骨架并直接写入缺失路径；已有文件和目录会跳过，不会覆盖。

初始化弹窗只收集作品名称，固定写入当前 Obsidian vault 根目录：

```text
作品设定主页.md
00_作品/
01_世界观/
02_大纲/
03_人物/
04_章节规划/
正文/
06_提案与变更/
```

后续如果模板需要由模型动态生成，或需要把初始化计划写入 trace，可再增加：

```text
POST /project/init/plan
```

## `POST /sync/plan`

计算 Markdown 文件同步计划，不写入 SQLite 业务表。Obsidian 插件会在手动同步时先调用该接口，再调用 `/sync/apply`。

请求：

```json
{
  "request_id": "uuid",
  "vault_id": "MyNovelVault",
  "files": [
    {
      "path": "作品设定主页.md",
      "content": "---\nnf_type: \"project\"\nproject: \"长夜\"\nstatus: \"draft\"\n---\n\n# 作品设定主页\n\n[[主角]] 出场。",
      "content_hash": "sha256...",
      "mtime": 1760000000000,
      "event": "upsert"
    },
    {
      "path": "旧设定.md",
      "content_hash": "deleted:旧设定.md",
      "event": "delete"
    }
  ]
}
```

响应：

```json
{
  "status": "success",
  "files_to_upsert": 1,
  "files_to_delete": 1,
  "skipped_unchanged": 0,
  "estimated_chunks": 1,
  "estimated_entities": 1,
  "estimated_mentions": 1,
  "estimated_planning_assets": 1,
  "warnings": [],
  "trace_id": "uuid"
}
```

## `POST /sync/apply`

执行 SQLite 派生索引同步。后端只写本地索引库，不写 Obsidian vault。

当前索引范围：

- `files`：路径、标题、mtime、hash、删除 tombstone。
- `chunks`：按 heading 或段落切分的 Markdown chunk，带 0-based 行号和 chunk hash。
- `entities`：来自 `[[wikilink]]` 和实体类 `nf_type` 文件的保守实体。
- `mentions`：wikilink mention，支持 `[[目标]]`、`[[目标|别名]]`、`[[目标#标题|别名]]`。
- `planning_assets`：来自 frontmatter `nf_type` 的规划资产索引。
- `planning_edges`：来自规划文件正文 `[[wikilink]]`、可选 `parents` / `related_plotlines` 和保守系统层级推断的规划关系。
- `chunks_fts`：chunk 级 FTS5/BM25 关键词索引，包含 chunk 原文、路径、heading、规划资产标题、wikilink 实体名/别名，并为连续中文生成 2/3 字 n-gram 增强 token。
- ChromaDB：可配置的本地 chunk 向量索引，metadata 绑定 SQLite chunk/file/planning/entity 信息。

规划资产的卷、章、场景和 beat 编号优先读取 frontmatter；缺失时会从路径和标题中的 `第01卷`、`第001章`、`场景01`、`beat01` 等常见模式兜底解析。`scene_list` 不需要维护 `scene` 字段。

响应：

```json
{
  "status": "success",
  "files_upserted": 1,
  "files_deleted": 0,
  "chunks_indexed": 2,
  "fts_chunks_indexed": 2,
  "vector_chunks_indexed": 2,
  "vector_chunks_deleted": 0,
  "vector_chunks_skipped": 0,
  "entities_upserted": 1,
  "mentions_indexed": 1,
  "planning_assets_indexed": 1,
  "planning_edges_indexed": 2,
  "skipped_unchanged": 3,
  "warnings": [],
  "trace_id": "uuid"
}
```

向量索引默认启用。embedding 优先使用 `NOVEL_FORGE_EMBEDDING_API_KEY` / `NOVEL_FORGE_EMBEDDING_BASE_URL` / `NOVEL_FORGE_EMBEDDING_MODEL`；未设置 embedding 专用 key 时，回退使用 `NOVEL_FORGE_OPENAI_API_KEY` / `NOVEL_FORGE_OPENAI_BASE_URL`。没有任何可用 key 或 embedding 失败时，SQLite/FTS 同步不会回滚；响应会降为 `partial_success`，并在 `warnings` 中说明向量索引跳过原因。

Hybrid RAG 已通过 `/retrieve/context` 接入。当前版本不做 LLM 实体抽取，Entity Linking 使用 SQLite 中已有实体名和 mention surface 的保守字符串匹配。

## `POST /search_fts`

调试用 FTS5 关键词检索接口。用于验证 SQLite FTS/BM25 召回，不会写 Obsidian vault，也不会调用模型。

请求：

```json
{
  "request_id": "uuid",
  "query": "玄铁令",
  "limit": 10,
  "file_path_prefix": "05_正文/",
  "source_types": ["author_text", "outline"]
}
```

`file_path_prefix` 和 `source_types` 可省略。连续中文关键词会使用索引期生成的 2/3 字 n-gram token 增强召回；单字中文查询不作为主要支持目标。

响应：

```json
{
  "status": "success",
  "results": [
    {
      "chunk_id": 7,
      "file_id": 3,
      "file_path": "05_正文/第01卷/第001章.md",
      "heading": "第001章",
      "start_line": 7,
      "end_line": 9,
      "source_type": "outline",
      "text": "# 第001章\n\n沈照握住玄铁令，秘火在掌心复燃。",
      "snippet": "# 第001章\n\n沈照握住[玄铁令]，秘火在掌心复燃。",
      "score": 0.000001,
      "matched_entities": ["沈照"]
    }
  ],
  "warnings": [],
  "trace_id": "uuid"
}
```

curl 示例：

```bash
curl -s http://127.0.0.1:8765/search_fts \
  -H 'Content-Type: application/json' \
  -d '{"request_id":"debug-fts-1","query":"秘火","limit":5}'
```

## `POST /search_vector`

调试用 ChromaDB 向量检索接口。它会对查询文本生成 embedding，并在本地 Chroma collection 中召回语义相近 chunk。该接口不会写 Obsidian vault。

请求：

```json
{
  "request_id": "uuid",
  "query": "能照出旧伤的火焰",
  "limit": 10,
  "file_path_prefix": "01_世界观/",
  "source_types": ["outline"],
  "entity_ids": [1],
  "project_name": "长夜",
  "volume_no": 1,
  "chapter_no": 1,
  "scene_no": null,
  "beat_no": null,
  "planning_asset_id": 12,
  "asset_type": "world"
}
```

所有过滤字段都可省略。`chapter_no`、`asset_type`、`source_types` 等标量条件会下推给 Chroma `where`；`entity_ids` 和 `file_path_prefix` 会 over-fetch 后在服务端过滤。

响应：

```json
{
  "status": "success",
  "results": [
    {
      "chunk_id": 7,
      "file_id": 3,
      "file_path": "01_世界观/秘火与玄铁令.md",
      "heading": "秘火与玄铁令",
      "start_line": 7,
      "end_line": 9,
      "source_type": "outline",
      "text": "秘火是一种能照出旧伤的苍白火焰。",
      "distance": 0.22,
      "score": 0.82,
      "metadata": {
        "chunk_id": 7,
        "file_id": 3,
        "file_path": "01_世界观/秘火与玄铁令.md",
        "asset_type": "world",
        "entity_ids": [],
        "entity_names": []
      },
      "matched_entities": []
    }
  ],
  "warnings": [],
  "trace_id": "uuid"
}
```

curl 示例：

```bash
curl -s http://127.0.0.1:8765/search_vector \
  -H 'Content-Type: application/json' \
  -d '{"request_id":"debug-vector-1","query":"能照出旧伤的火焰","limit":5}'
```

## `POST /retrieve/context`

统一 Hybrid RAG 调试接口。它会组合 Entity Linking、Planning Asset Retrieval、实体 mention 图谱召回、FTS5/BM25 和 ChromaDB 向量召回，合并去重后 rerank，并返回 packed context 与可解释 reasons。该接口只读本地派生索引，不写 vault。

请求：

```json
{
  "request_id": "uuid",
  "query": "沈照拿到玄铁令后秘火照出旧伤，下一章该遵守哪些设定",
  "current_file": "05_正文/第01卷/第001章.md",
  "selection": "",
  "nearby_text": "光标附近正文",
  "limit": 12,
  "max_context_chars": 10000,
  "include_debug": true,
  "file_path_prefix": null,
  "source_types": [],
  "project_name": "长夜",
  "volume_no": 1,
  "chapter_no": 1,
  "scene_no": null,
  "beat_no": null
}
```

响应：

```json
{
  "status": "success",
  "packed_context": "## Planning Assets\n- [chapter_goal] 第001章 ...",
  "sections": [
    {
      "title": "Planning Assets",
      "content": "- [chapter_goal] 第001章 ...",
      "citations": ["04_章节规划/第01卷/第001章.md"]
    }
  ],
  "hits": [
    {
      "file_path": "01_世界观/秘火与玄铁令.md",
      "chunk_id": 7,
      "score": 0.82,
      "sources": ["fts", "planning", "vector"],
      "reasons": ["planning asset keyword match: world / 秘火, 玄铁", "vector similarity score 0.710"],
      "matched_entities": ["沈照"],
      "snippet": "秘火能够照出被誓约遮蔽的[旧伤]...",
      "metadata": {
        "asset_type": "world",
        "start_line": 7,
        "end_line": 9,
        "source_type": "outline"
      }
    }
  ],
  "planning_assets": [],
  "warnings": [],
  "trace_id": "uuid"
}
```

如果 embedding key 未配置或向量检索失败，接口会返回 `partial_success` 风格 warning，但仍保留 Planning Asset + FTS + graph 召回结果。`/retrieve/context` 的响应 schema 保持兼容。`/agent/chat`、续写、规划和一致性检查内部会先通过 ContextPolicy 复用 HybridRetriever，再把 `retrieval_context`、章节 frontmatter `summary`、现有图谱信号和当前正文打包成强 schema EvidencePack；prompt 消费 EvidencePack 的分区文本，trace 保存完整 EvidencePack 和 `budget_report`，主响应仍只返回兼容的 `retrieval_context`。

## `POST /retrieve/planning-context`

调试用规划上下文检索接口。它从当前规划资产、文件路径或卷/章/场景编号出发，沿 `planning_edges` 向上查找章节目标、卷纲、系列大纲等上游规划。默认只返回上游；需要查看下游资产时设置 `include_descendants: true`。

请求：

```json
{
  "request_id": "uuid",
  "current_file": "04_章节规划/第01卷/第001章_场景.md",
  "max_depth": 4,
  "max_assets": 20
}
```

也可以用编号检索：

```json
{
  "request_id": "uuid",
  "project_name": "长夜",
  "volume_no": 1,
  "chapter_no": 1
}
```

响应：

```json
{
  "status": "success",
  "seed_assets": [
    {
      "id": 12,
      "file_id": 21,
      "file_path": "04_章节规划/第01卷/第001章_场景.md",
      "asset_type": "scene_list",
      "title": "第001章场景列表",
      "status": "draft",
      "project_name": "长夜",
      "volume_no": 1,
      "chapter_no": 1,
      "scene_no": null,
      "beat_no": null,
      "summary": "场景顺序...",
      "metadata": {},
      "depth": 0,
      "direction": "seed"
    }
  ],
  "assets": [
    { "id": 12, "file_id": 21, "file_path": "04_章节规划/第01卷/第001章_场景.md", "asset_type": "scene_list", "title": "第001章场景列表", "status": "draft", "depth": 0, "direction": "seed" },
    { "id": 11, "file_id": 20, "file_path": "04_章节规划/第01卷/第001章.md", "asset_type": "chapter_goal", "title": "第001章", "status": "draft", "depth": 1, "direction": "ancestor" }
  ],
  "edges": [
    {
      "id": 31,
      "source_asset_id": 12,
      "target_asset_id": 11,
      "source_entity_id": null,
      "target_entity_id": null,
      "relation_type": "derives_from",
      "weight": 0.75,
      "confidence": 0.75,
      "source_type": "system_hierarchy"
    }
  ],
  "warnings": [],
  "trace_id": "uuid"
}
```

当前 edge 来源：

- `wikilink_mention`：规划资产正文里的 `[[ ]]` 指向的实体。
- `frontmatter_parent`：可选 `parents` 指向的父规划资产。
- `frontmatter_related_plotlines`：`related_plotlines` 指向的情节线。
- `system_hierarchy`：按 `series_outline -> volume_outline -> chapter_goal -> scene_list -> scene_beat -> draft_chunk` 推断的基础层级。

`related_entities` 不作为普通用户需要维护的字段；用户自然写入的 `[[ ]]` 是实体关联的主要来源。

## `POST /generate`

续写命令使用：

```text
NovelForge: Continue Writing
```

当请求 `mode == "continue"` 时，服务端会运行 LangGraph `StateGraph` 版 ContinueWritingGraph：

```text
Request Planner
Retrieve Context
Chapter Intent
Context Composer
Planning Constraints
Rule Stack Builder
Writer
Patch Builder
Planning Reviewer
Response Builder
Trace Payload
```

Graph 会读取 Hybrid RAG `packed_context`、planning assets、top hits、当前文件、光标附近正文和用户 prompt，并生成 `chapter_intent`、`context_package`、`rule_stack`，再从章节目标、场景列表和 scene beat 提取结构化 `planning_constraints` 注入 Writer / Planning Reviewer。返回仍使用 `GenerationResponse` / `Patch` 结构，插件写入流程不变：先授权，再检查 `patch.auto_apply` 和 `base_content_hash`，最后插入正文。

`GenerationResponse` 对 continue 额外包含：

```json
{
  "retrieval_context": {
    "status": "success",
    "packed_context": "...",
    "sections": [],
    "hits": [],
    "planning_assets": [],
    "warnings": [],
    "trace_id": "uuid-retrieval"
  },
  "planning_review": {
    "status": "pass",
    "summary": "规划检查通过。",
    "warnings": [],
    "evidence_refs": [
      "04_章节规划/第01卷/第001章.md"
    ],
    "proposal_suggestions": [],
    "raw": {}
  },
  "proposal_suggestions": []
}
```

`proposal_suggestions` 是待确认变更入口。步骤 11 后，`/generate mode=continue`、`/planning/reconcile` 和 `/agent/chat` 返回的合法 suggestions 会持久化到 SQLite `proposals` 表，并回填 `proposal_id`；后端仍不会直接写 vault。

```json
{
  "proposal_id": 12,
  "proposal_type": "planning_deviation",
  "target_path": "04_章节规划/第01卷/第001章_场景01_beat01.md",
  "summary": "建议确认是否把新转折纳入当前 beat。",
  "rationale": "续写引入了规划中没有的转折。",
  "risk_level": "medium",
  "confidence": 0.72,
  "evidence_refs": [
    "04_章节规划/第01卷/第001章_场景01_beat01.md"
  ],
  "payload": {}
}
```

当前 proposal 类型：

- `planning_deviation`
- `planning_asset_update`
- `new_entity`
- `new_alias`
- `new_fact`
- `new_relation`

Planning Reviewer 行为：

- `pass`：正常返回 insert patch，`patch.auto_apply=true`。
- `warning`：返回 insert patch，`patch.auto_apply=true`，warnings 同时进入 response 和 patch；如果正文偏离规划，可返回 `planning_deviation` proposal suggestion；AI 腔检测只产生 warning / info，不进入 proposal。
- `fail` 或 reviewer JSON 不可解析：返回 `status=partial_success`，保留 patch 预览，但 `patch.auto_apply=false`；非法 JSON 不生成 proposal suggestion。

Trace 会保存 `runner.engine=langgraph`、request、request planner、retrieval request/response、chapter runtime contract、planning constraints、writer prompt/result、deterministic reviewer findings（含 AI 腔检测）、reviewer prompt/result、planning review、patch、final response；`token_usage.raw` 中区分 `writer` 和 `reviewer`。

## `POST /planning/expand`

规划扩展 workflow。服务端内部由 LangGraph `PlanningWorkflowGraph` 编排，Agent Chat 支持 slash 命令：

```text
/expand scenes
/expand beats
```

请求：

```json
{
  "request_id": "uuid",
  "mode": "chapter_to_scene_list",
  "current_file": "04_章节规划/第01卷/第001章.md",
  "current_file_content": "当前规划文件全文",
  "current_file_hash": "sha256...",
  "user_prompt": "可选补充要求",
  "nearby_text": "可选附近内容",
  "vault_files": ["04_章节规划/第01卷/第001章.md"],
  "max_output_tokens": 6000
}
```

`mode` 可选：

- `chapter_to_scene_list`：从 `chapter_goal` 生成 `scene_list` Markdown；默认目标路径为同目录 `<章节文件名>_场景.md`。
- `scene_list_to_beats`：从 `scene_list` 生成多个 `scene_beat` Markdown；默认目标路径模式为同目录 `<章节前缀>_场景NN_beatMM.md`。

响应使用 `PlanningWorkflowResponse`：

```json
{
  "status": "success",
  "assistant_message": "我会创建场景列表。",
  "actions": [
    {
      "action_id": "uuid",
      "type": "create_file",
      "target_path": "04_章节规划/第01卷/第001章_场景.md",
      "summary": "创建第001章场景列表",
      "risk": "medium",
      "base_content_hash": null,
      "old_text": null,
      "new_text": null,
      "content": "---\nnf_type: \"scene_list\"\n..."
    }
  ],
  "proposal_suggestions": [],
  "warnings": [],
  "trace_id": "uuid",
  "token_usage": {},
  "retrieval_context": {}
}
```

后端只返回待授权 actions，不直接写 vault。模型非法 JSON 时返回 `partial_success`，`actions=[]`。Trace 会保存 LangGraph runner、retrieval context、prompt、provider result 和 response。

## `POST /planning/reconcile`

规划 reconcile workflow。服务端内部由 LangGraph `PlanningWorkflowGraph` 编排，Agent Chat 支持 slash 命令：

```text
/reconcile
```

请求：

```json
{
  "request_id": "uuid",
  "current_file": "05_正文/第01卷/第001章.md",
  "current_file_content": "当前正文全文",
  "current_file_hash": "sha256...",
  "selection": "",
  "nearby_text": "光标附近正文",
  "user_prompt": "可选补充要求",
  "vault_files": ["05_正文/第01卷/第001章.md"],
  "max_output_tokens": 6000
}
```

Workflow 会检索当前正文关联的 chapter goal、scene list 和 scene beat。若能安全定位规划文件中的唯一 `old_text`，可返回 `modify_file` action；若偏离较大或无法可靠修改，则返回 `planning_deviation` proposal suggestion。后端不会直接修改正文或规划文件。

## Proposal APIs

Proposal 是本地 SQLite 中的待确认 workflow 状态，不是正式事实源。接受 proposal 只改变 proposal 状态；真正的 Markdown 写入仍由插件端对 `accept_actions` 做授权并执行。

### `POST /proposals/list`

请求：

```json
{
  "request_id": "uuid",
  "status": "pending",
  "proposal_type": "new_entity",
  "limit": 100
}
```

`status` 可为 `pending`、`accepted`、`rejected`、`all`；`proposal_type` 可省略。

响应：

```json
{
  "status": "success",
  "proposals": [
    {
      "proposal_id": 12,
      "proposal_type": "new_entity",
      "status": "pending",
      "target_path": null,
      "summary": "新增功法焚天九转",
      "rationale": "正文中首次出现。",
      "risk_level": "medium",
      "confidence": 0.74,
      "evidence_refs": ["05_正文/第01卷/第001章.md"],
      "payload": {
        "canonical_name": "焚天九转",
        "entity_type": "skill"
      },
      "accept_actions": [
        {
          "action_id": "uuid",
          "type": "create_file",
          "target_path": "01_世界观/焚天九转.md",
          "summary": "创建新实体：焚天九转",
          "risk": "medium",
          "content": "---\nnf_type: \"skill\"\n..."
        }
      ],
      "source_request_id": "uuid",
      "source_trace_id": "uuid",
      "source_endpoint": "/agent/chat",
      "warnings": [],
      "created_at": "2026-05-08T00:00:00+00:00",
      "updated_at": "2026-05-08T00:00:00+00:00",
      "decided_at": null
    }
  ],
  "warnings": [],
  "trace_id": "uuid"
}
```

### `POST /proposals/accept`

请求：

```json
{
  "request_id": "uuid",
  "proposal_id": 12
}
```

响应返回更新后的 `ProposalRecord`。该接口不会写 vault；插件应先授权并执行 `accept_actions`，成功后再调用本接口。没有 `accept_actions` 的 proposal 也可以被标记为 accepted，用于表示作者已手动处理。

### `POST /proposals/reject`

请求同 accept。响应返回更新后的 `ProposalRecord`。已处理过的 proposal 再次 accept / reject 会返回 `partial_success` 和 warning。

## `POST /rewrite`

改写命令使用：

```text
NovelForge: Rewrite Selection
```

返回单操作 patch，插件在用户授权后只替换选区，并校验 `base_content_hash` 与选区文本。

服务端内部由 LangGraph `RewriteGraph` 编排，响应仍使用 `GenerationResponse` / `Patch`。Trace 会保存 LangGraph runner、prompt、provider result、patch builder 和 response。

### `/generate` 与 `/rewrite` 请求示例

```json
{
  "request_id": "uuid",
  "current_file": "第一卷/第10章.md",
  "cursor_position": { "line": 120, "ch": 8 },
  "selection": "",
  "nearby_text": "光标附近正文",
  "user_prompt": "主角察觉异样，继续写",
  "mode": "continue",
  "write_policy": {
    "allow_patch": true,
    "allow_new_entity_proposal": false,
    "allow_fact_update_proposal": false,
    "link_density": "light"
  },
  "base_content_hash": "sha256...",
  "selection_range": null,
  "max_output_tokens": 6000
}
```

## `POST /trace/get`

```json
{
  "trace_id": "uuid"
}
```

返回服务器保存的 JSON trace。该接口也服务于 Obsidian 插件的开发模式 trace viewer，用于在 `/agent/chat` 完成后展示后端 agent 中间过程。LangGraph workflow trace 会包含 `runner.engine=langgraph`、graph 名称和 stages，同时保留 request、retrieval context、prompt、provider result、response 等 viewer 可读字段。开发模式只读取已保存 trace，不改变现有后端 API schema，也不是实时流式事件接口。
