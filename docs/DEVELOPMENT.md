# NovelForge 开发与启动指南

本指南覆盖本地启动、Obsidian 测试安装、日常开发和验证。当前实现进度见 [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md)，接口协议见 [API.md](API.md)，长期架构见 [Architecture design.md](Architecture%20design.md)。

## 代码结构

```text
plugin/   Obsidian 插件，TypeScript
server/   本地 FastAPI 服务，Python
docs/     架构、进度、API、开发与启动文档
```

关键插件模块：

- `plugin/src/main.ts`：插件入口、命令注册、设置页、续写/改写命令和 patch 应用。
- `plugin/src/chat-view.ts`：Agent Chat 面板、`@file` 上下文、工具卡片渲染、用户模式 RAG debug 和开发模式 trace viewer。
- `plugin/src/project-init.ts`：小说项目初始化骨架和 Markdown 模板。
- `plugin/src/file-ops.ts`：写入工具执行器。
- `plugin/src/authorization.ts`：用户授权弹窗。
- `plugin/src/api.ts`：本地服务 HTTP 客户端。

关键服务端模块：

- `server/src/novel_forge_server/main.py`：FastAPI 路由。
- `server/src/novel_forge_server/continue_writing.py`：LangGraph 版 ContinueWritingGraph、Planning Reviewer 和 trace payload。
- `server/src/novel_forge_server/workflows/`：公共 LangGraph runtime、AgentRouterGraph、AgentChatGraph、RewriteGraph。
- `server/src/novel_forge_server/planning_workflow.py`：LangGraph 版 PlanningWorkflowGraph 和规划 action/proposal 解析。
- `server/scripts/generate_langgraph_mermaid.py`：用 LangGraph `draw_mermaid()` 生成 `docs/langgraph-workflows.md`。
- `server/src/novel_forge_server/agent.py`：Agent Chat 请求处理与 JSON action 解析。
- `server/src/novel_forge_server/prompts.py`：生成和 Agent Chat prompt。
- `server/src/novel_forge_server/patches.py`：单操作 patch 生成。
- `server/src/novel_forge_server/trace_store.py`：JSON trace。
- `server/src/novel_forge_server/providers/openai_provider.py`：OpenAI-compatible provider。

## 1. 配置模型

复制环境变量文件：

```bash
cd /home/hcr/project/NovelForge/server
cp .env.example .env
```

OpenAI 示例：

```env
NOVEL_FORGE_OPENAI_API_KEY=sk-your-openai-key
NOVEL_FORGE_OPENAI_MODEL=gpt-4.1-mini
NOVEL_FORGE_OPENAI_BASE_URL=
NOVEL_FORGE_TRACE_DIR=traces
NOVEL_FORGE_INDEX_DB_PATH=data/novel_forge.sqlite
NOVEL_FORGE_VECTOR_INDEX_ENABLED=true
NOVEL_FORGE_CHROMA_PATH=data/chroma
NOVEL_FORGE_CHROMA_COLLECTION=novel_forge_chunks
NOVEL_FORGE_EMBEDDING_API_KEY=
NOVEL_FORGE_EMBEDDING_BASE_URL=
NOVEL_FORGE_EMBEDDING_MODEL=text-embedding-3-small
NOVEL_FORGE_EMBEDDING_BATCH_SIZE=64
NOVEL_FORGE_API_KEY=
```

OpenAI-compatible 服务示例：

```env
NOVEL_FORGE_OPENAI_API_KEY=sk-your-provider-key
NOVEL_FORGE_OPENAI_MODEL=your-model-name
NOVEL_FORGE_OPENAI_BASE_URL=https://your-provider.example.com
NOVEL_FORGE_TRACE_DIR=traces
NOVEL_FORGE_INDEX_DB_PATH=data/novel_forge.sqlite
NOVEL_FORGE_VECTOR_INDEX_ENABLED=true
NOVEL_FORGE_CHROMA_PATH=data/chroma
NOVEL_FORGE_CHROMA_COLLECTION=novel_forge_chunks
NOVEL_FORGE_EMBEDDING_API_KEY=sk-your-embedding-provider-key
NOVEL_FORGE_EMBEDDING_BASE_URL=https://your-embedding-provider.example.com
NOVEL_FORGE_EMBEDDING_MODEL=text-embedding-3-small
NOVEL_FORGE_EMBEDDING_BATCH_SIZE=64
NOVEL_FORGE_API_KEY=
```

`NOVEL_FORGE_API_KEY` 是插件访问本地服务的共享密钥，不是模型 key。留空表示本地服务不要求插件传密钥。
`NOVEL_FORGE_INDEX_DB_PATH` 是 SQLite 派生索引库位置，默认写入 `server/data/novel_forge.sqlite`。
`NOVEL_FORGE_CHROMA_PATH` 是 ChromaDB 本地向量库目录，默认写入 `server/data/chroma`。
`NOVEL_FORGE_EMBEDDING_API_KEY` / `NOVEL_FORGE_EMBEDDING_BASE_URL` 用于向量索引，可与生成小说的 `NOVEL_FORGE_OPENAI_API_KEY` / `NOVEL_FORGE_OPENAI_BASE_URL` 分开。未设置 embedding 专用配置时，会回退使用 OpenAI 生成配置。
向量索引默认启用；如果 embedding 专用配置和 OpenAI 生成配置都没有可用 key，同步仍会完成 SQLite/FTS，并用 warning 标记向量索引跳过。

## 2. 启动后端

```bash
cd /home/hcr/project/NovelForge/server
uv sync --extra dev
uv run uvicorn novel_forge_server.main:app --reload --host 127.0.0.1 --port 8765
```

检查服务：

```text
http://localhost:8765/health
```

返回 JSON 中包含 `"status": "ok"` 即表示服务可用。修改 `.env` 后需要重启后端。
返回 JSON 中的 `index_db_path` 可用于确认当前索引库位置。

## 3. 构建插件

```bash
cd /home/hcr/project/NovelForge/plugin
npm install
npm run build
```

构建产物：

```text
plugin/main.js
plugin/manifest.json
plugin/styles.css
```

如果 WSL 中 `npm run build` 调到了 Windows 版 Node/npm，可临时使用项目内 Linux esbuild 二进制：

```bash
cd /home/hcr/project/NovelForge/plugin
./node_modules/@esbuild/linux-x64/bin/esbuild src/main.ts --bundle --external:obsidian --format=cjs --target=es2018 --outfile=main.js --minify
```

长期建议在 WSL 内安装 Linux 版 Node.js。

## 4. 安装到测试 vault

创建插件目录：

```bash
mkdir -p /home/hcr/vaults/TestNovel/.obsidian/plugins/novel-forge
```

复制插件文件：

```bash
cp /home/hcr/project/NovelForge/plugin/manifest.json \
   /home/hcr/project/NovelForge/plugin/main.js \
   /home/hcr/project/NovelForge/plugin/styles.css \
   /home/hcr/vaults/TestNovel/.obsidian/plugins/novel-forge/
```

Windows 版 Obsidian 可通过 WSL 路径打开 vault：

```text
\\wsl$\<YourDistroName>\home\hcr\vaults\TestNovel
```

发行版名称可在 PowerShell 中查看：

```powershell
wsl -l -v
```

在 Obsidian 中进入：

```text
Settings -> Community plugins -> NovelForge
```

设置本地服务地址：

```text
http://localhost:8765
```

如果后端 `.env` 设置了 `NOVEL_FORGE_API_KEY`，请在插件的 `Server API key` 中填入同一个值。

## 5. 测试主流程

Agent Chat：

```text
NovelForge: Open Agent Chat
```

测试输入：

```text
帮我润色当前段落，只修改必要的地方。
```

预期行为：

- 插件把当前文件、选区、附近正文和 vault 文件列表发送给后端。
- 后端返回 Agent 回复和可能的文件 actions。
- 插件显示工具卡片和 diff 预览。
- 用户授权后才写入 vault。
- trace 写入 `server/traces/`。

显式读取文件：

```text
根据 @设定/人物.md 和当前章节，新建一个 设定/人物/沈照.md 文件，整理这个人物目前的信息。
```

路径包含空格时使用：

```text
读取 @<素材/world notes.json> 并整理要点。
```

项目初始化：

```text
NovelForge: Initialize Novel Settings
```

也可以在 Agent Chat 面板点击文件夹加号按钮。插件会弹窗询问作品名称，固定写入当前 Obsidian vault 根目录，跳过已存在路径，并直接创建缺失的目录与 Markdown 模板。

SQLite 索引同步：

```text
NovelForge: Sync SQLite Index
```

也可以在 Agent Chat 面板点击数据库按钮。插件会把 Markdown 文件发送给后端：

- 有 dirty 队列时只同步被创建、修改、改名或删除的 Markdown 文件。
- dirty 队列为空时全量同步当前 vault 的 Markdown 文件。
- 同步只写 `NOVEL_FORGE_INDEX_DB_PATH` 指向的 SQLite 派生索引，不改 vault，也不需要写入授权。
- 项目初始化和 Agent 工具写入成功后，相关 Markdown 文件会进入 dirty 队列。
- 同步会维护 `planning_edges`、`chunks_fts` 和 ChromaDB 向量索引，Notice 中会显示 planning edges、FTS chunks 与 vector chunks 数量。

规划上下文调试可直接调用后端：

```bash
curl -s http://127.0.0.1:8765/retrieve/planning-context \
  -H 'Content-Type: application/json' \
  -d '{"request_id":"debug-planning-1","current_file":"04_章节规划/第01卷/章节目标索引.md","max_depth":4}'
```

如果配置了 `NOVEL_FORGE_API_KEY`，需要额外添加 `X-NovelForge-Key` 请求头。

FTS5 关键词检索调试可直接调用后端：

```bash
curl -s http://127.0.0.1:8765/search_fts \
  -H 'Content-Type: application/json' \
  -d '{"request_id":"debug-fts-1","query":"秘火","limit":5}'
```

该接口返回 BM25 score、chunk 路径、行号、snippet 和 matched entities。连续中文短词使用内置 2/3 字 n-gram 增强，因此 `秘火`、`玄铁令` 这类无空格关键词可以命中。

ChromaDB 向量检索调试可直接调用后端：

```bash
curl -s http://127.0.0.1:8765/search_vector \
  -H 'Content-Type: application/json' \
  -d '{"request_id":"debug-vector-1","query":"能照出旧伤的火焰","limit":5}'
```

该接口返回 distance、score、chunk 路径、行号、metadata 和 matched entities。它优先使用 `NOVEL_FORGE_EMBEDDING_API_KEY`、`NOVEL_FORGE_EMBEDDING_BASE_URL` 和 `NOVEL_FORGE_EMBEDDING_MODEL`；如果缺少 embedding key，会回退到生成模型的 OpenAI-compatible 配置。同步阶段如果没有任何可用 key，会跳过向量索引但不影响 SQLite/FTS。

旧命令仍可用：

```text
NovelForge: Continue Writing
NovelForge: Rewrite Selection
```

续写会在光标处插入内容；改写只替换当前选区。两者仍使用单 patch 和 `base_content_hash` 校验。

## Agent Chat 数据流

1. 用户打开 `NovelForge: Open Agent Chat`。
2. 插件收集最后聚焦文件、选区、附近正文、vault 文件列表和显式 `@file` 文件全文。
3. 插件调用 `POST /agent/chat`。
4. 后端调用 OpenAI-compatible 模型，要求返回严格 JSON。
5. 插件将后端 actions 转为工具卡片：
   - `create_file` -> `Write`
   - `modify_file` -> `Edit`
   - `create_folder` -> `CreateFolder`
   - `delete_file` -> `Delete`
6. 用户授权后，插件通过 Obsidian vault API 写入。
7. 后端保存 trace。
8. 如果 Agent Chat 处于开发模式，插件会用响应中的 `trace_id` 继续调用 `POST /trace/get`，并在当前 assistant 消息下方展示完整 trace。

## Agent Chat 开发模式

Agent Chat 面板右上角有 `用户 / 开发` 模式切换：

- 用户模式是默认模式，保留常规聊天、工具卡片、授权写入和折叠式 RAG debug panel。
- 开发模式用于本地调试后端 agent 中间过程。每次 `/agent/chat` 返回后，插件会通过 `/trace/get` 拉取 trace，并展示 request、retrieval context、prompt、provider result、response、错误信息和原始 JSON。
- 开发模式不是实时流式执行视图；它展示的是本次请求完成后后端已保存的 trace。
- 如果 `/trace/get` 失败，面板只显示 trace 加载错误，不影响 assistant 回复、工具卡片和授权写入。

## 项目初始化实现

`NovelForge: Initialize Novel Settings` 当前完全在插件端生成初始化计划：

- 只询问作品名称。
- 固定写入当前 Obsidian vault 根目录。
- 跳过已存在路径。
- 直接创建缺失的目录和 Markdown 模板。

模板定义集中在 `plugin/src/project-init.ts` 的 `projectTemplates()`。新增或调整规划模板时优先修改这里，并保持 frontmatter 的 `nf_type` 可被后续规划资产索引复用。

## 日常验证

常规改动后至少运行：

```bash
cd server && uv run pytest
cd plugin && npm run build
```

刷新当前已实现 LangGraph workflow 的 Mermaid 文档：

```bash
cd server && uv run python scripts/generate_langgraph_mermaid.py
```

涉及 API schema、prompt JSON 协议或文件写入工具时，需要额外手动检查 Obsidian 插件：

- Agent Chat 是否能打开。
- `@file` 补全是否正常。
- 工具卡片是否显示预览。
- 授权后是否只写入目标文件。
- 初始化命令是否固定写入当前 Obsidian vault 根目录，并跳过已存在文件且不覆盖。
- SQLite 同步命令是否能显示 files/chunks/entities/mentions/planning assets/planning edges 统计。
- 修改包含 `[[主角]]` 的 Markdown 后同步，SQLite 中是否出现对应 entity 和 mention。
- 在章节目标或场景规划文件正文中写入 `[[主角]]` 后同步，SQLite 中是否出现 `wikilink_mention` 来源的 `involves_entity` planning edge。
- 调用 `/retrieve/planning-context` 是否能从正文 `draft_chunk` 返回 scene beat、场景列表、章节目标、卷纲、系列大纲等上游 assets；场景列表文件不需要维护 `scene` frontmatter。
- 调用 `/retrieve/context` 是否能返回 packed context、可解释 rerank reasons，并在 embedding 不可用时降级为 Planning Asset + FTS + graph。
- `/generate mode=continue` trace 是否包含 `chapter_runtime`、`planning_constraints` 和 AI 腔 deterministic findings，Writer / Planning Reviewer prompt 是否能看到章节目标、场景列表、scene beat 约束和文风规则。
- 使用 `Obsidian_test` 偏离样例时，`/generate mode=continue` 是否返回 `planning_deviation` 类型的 `proposal_suggestions`，且持久化为 pending proposal，但不直接写 vault。
- Agent Chat 输入 `/expand scenes` 是否只调用 `/agent/chat`，并由后端 Orchestrator 进入 planning expand 后把返回 actions 渲染成工具卡片。
- Agent Chat 输入 `/expand beats` 是否只调用 `/agent/chat`，并由后端 Orchestrator 进入 `scene_list_to_beats` 后生成 scene beat 写入卡片。
- Agent Chat 输入 `/reconcile` 是否只调用 `/agent/chat`，并由后端 Orchestrator 进入 planning reconcile 后返回规划 action 或 `planning_deviation` suggestion。
- Agent Chat 输入自然语言“帮我把当前章节目标拆成场景列表”是否只调用 `/agent/chat`，并进入 planning expand。
- Agent Chat 输入自然语言“把这个场景列表拆成 beat”是否只调用 `/agent/chat`，并进入 `planning_expand mode=scene_list_to_beats`。
- Agent Chat 输入自然语言“根据当前正文反向同步规划”是否只调用 `/agent/chat`，并进入 planning reconcile。
- Agent Chat 输入“继续写当前章节”是否只调用 `/agent/chat`，并返回追加到当前文件末尾的 `modify_file` action。
- Agent Chat 在第 N 章打开时输入“续写/写第 N+1 章”是否只调用 `/agent/chat`，并返回创建下一章文件的 `create_file` action。
- Agent Chat 在第 N 章打开时输入“续写/写第 N+2 章”是否返回澄清且不生成 action，避免跳章写入。
- Agent Chat 多章节写作 trace 是否包含 `multi_agent.version=writing-v1`、每章 `evidence_pack`、`writer`、`reviewers`、`coordinator`、`patch_safety`。
- 多章节写作中 ContinuityReviewer fail 是否最多触发一次 retry，retry 后仍 fail 是否不生成 action；Planning warning 是否允许 action 并返回 `planning_deviation` proposal；PatchSafety fail 是否绝对不生成 action。
- 普通自然语言“帮我润色当前段落”是否只调用 `/agent/chat`，并走普通 Agent Chat 子图。
- `/planning/expand` 和 `/planning/reconcile` trace 是否包含 LangGraph runner、request、retrieval context、prompt、provider result 和 response。
- `/agent/chat`、`/agent/route` 和 `/rewrite` trace 是否包含 LangGraph runner、graph 名称、stages 和原有 viewer 可读字段。
- 自然语言触发规划 workflow 时，开发模式是否展示 `SystemGraph` trace，并能看到 planner、risk_gate、selected workflow、retrieval context、executor trace 和 final response。
- `/agent/chat`、`/generate mode=continue` 或 `/planning/reconcile` 返回 proposal suggestions 后，`/proposals/list` 是否能看到 pending proposal，且 response / trace 中包含 `proposal_id` 和 `persisted_proposals`。
- 打开 `NovelForge Proposals` 面板后是否能刷新 pending proposals、拒绝 proposal；有 `accept_actions` 时是否先弹出授权再写入 Markdown，并把写入路径加入 dirty sync 队列。
- 无自动 `accept_actions` 的 proposal 是否能清楚显示“无自动写入动作”，并允许仅标记 accepted / rejected。
- Agent Chat 回复下方是否显示折叠式 RAG debug panel，且 prompt trace 中包含 `retrieval_context`。
- Agent Chat 默认用户模式是否保持原有显示；切换到开发模式后，下一次回复下方是否显示 trace viewer。
- 开发模式 trace viewer 是否能看到 request、retrieval context、prompt、provider result、response 和 raw trace JSON。
- `/trace/get` 不可用或 trace 缺失时，开发模式是否只显示错误状态，且不影响聊天回复和 action 授权。
- 真实 embedding smoke 可按需运行：`NOVEL_FORGE_RUN_REAL_EMBEDDING_TEST=1` 并配置 embedding key 后执行 `cd server && uv run pytest tests/test_retrieval.py -k real_embedding`。

## 当前工程边界

- 后端不直接写 vault。
- Agent Chat 当前不是流式响应。
- Agent Chat 开发模式显示请求完成后的 SystemGraph workflow trace；多章节写作会合并委托 Orchestrator 的 `agent_loop.steps` 和 `multi_agent.chapter_runs`。它仍不显示实时执行事件流，`/agent/route` trace 只用于兼容接口直接调试。
- 初始化计划不写后端 trace。
- SQLite 基础索引已支持 `files/chunks/entities/mentions/planning_assets/planning_edges/chunks_fts/proposals`，ChromaDB 已支持 chunk 向量索引；除 proposal workflow 状态外，其余仍是派生索引。
- Agent Chat 写入工具不以 `base_content_hash` 作为主要安全机制。
- `/generate` 和 `/rewrite` 仍使用单 patch 与 hash 校验；其中 `/generate mode=continue` 走 ContinueWritingGraph，`/rewrite` 走 RewriteGraph。
- FTS5、ChromaDB 和 Hybrid RAG 已可调试检索；SystemGraph、AgentOrchestrator、ContinueWriting、PlanningWorkflow、ConsistencyCheck、AgentRouter、AgentChat 和 Rewrite 已由 LangGraph `StateGraph` 执行。`/agent/chat` 进入 SystemGraph；ContextPolicy + 强 schema EvidencePack 已接入普通聊天、续写、规划、一致性检查和多章节写作，主响应保持 `retrieval_context` 兼容，完整 EvidencePack 进入 trace；`multi_chapter_write` 过渡期委托 AgentOrchestrator，并保留 Writer + 并行 reviewer + Coordinator + PatchSafety 的 multi-agent writing v1；planning workflow 和 Agent Chat 已能持久化 proposal suggestions；完整 WritingGraph、Project / World / Series / Volume / Arc / Plotline 独立规划子图、facts 时间线和完整 Consistency Reviewer 尚未实现。

## 故障排查

Obsidian 无法访问服务器时，可查询 WSL IP：

```bash
hostname -I
```

然后在插件设置中使用：

```text
http://<WSL-IP>:8765
```

新终端找不到 `uv`：

```bash
source ~/.bashrc
uv --version
```

检查是否误用了 Windows 版 Node/npm：

```bash
which node
which npm
```

如果路径指向 `/mnt/...`，建议在 WSL 内安装 Linux 版 Node.js，或使用第 3 步的 esbuild 备用构建命令。
