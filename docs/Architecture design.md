# 网文智写 Agent 系统架构方案 

> 版本：MVP+ 长篇规划增强版  
> 目标：在原 Obsidian 插件版 MVP 方案基础上，补强 **长篇规划资产层、项目初始化、Hybrid RAG、GraphRAG、实体消歧、事实时间线、Agent 控制、状态变更提案、失败兜底与评估体系**，使方案更适合百万字级长期小说创作场景。

---

## 0. 方案定位

本系统面向网文作者，目标不是替代 Obsidian，也不是做一个完全自动写书的黑盒系统，而是在 Obsidian 的 Markdown 写作环境中提供一个可追溯、可控、可逐步沉淀记忆的 AI 写作辅助系统。

系统核心能力：

1. 初始化小说设定骨架，引导作者补全世界观、系列大纲、卷纲、人物弧光、情节线、章节目标、场景与 beat；
2. 自动维护小说正文、设定、人物、地点、物品、势力、事件等长期记忆；
3. 管理世界观设定、系列大纲、卷大纲、主要人物弧光、分卷情节线、章节目标、场景列表、场景 beat 等长篇规划资产；
4. 允许用户与 Agent 对话生成、补全、拆解、审校和重构这些规划资产；
5. 基于当前章节、选区、光标上下文、历史正文、设定和上游规划资产进行续写、改写、问答、设定整理和吃书检查；
6. 使用 **Graph + Keyword + Vector** 的混合检索，避免单纯向量检索不稳定；
7. 使用 **事实时间线** 和 **角色知情状态** 降低前后文冲突；
8. 使用 **受控 Agent Workflow** 处理开放写作请求，但不允许 Agent 直接任意写文件或污染事实库；
9. 段落生成尽量从章节目标、场景 beat、人物弧光、情节线、卷纲和世界观硬规则逐层收束，而不是只依赖临场 prompt；
10. 自动生成适量 `[[双链标注]]`，但不污染正文阅读体验；
11. 所有高风险变更通过 proposal 机制进入待确认状态；
12. 每次 AI 请求保留 trace、证据、成本和 patch 记录，便于调试和回滚。

一句话概括：

> 这是一个以 Obsidian 为写作宿主、以 Markdown 规划资产和本地 Hybrid GraphRAG 为长期记忆、以受控 Agent Workflow 为执行层、以 proposal 与 trace 机制保证可控性的网文智写系统。

---

## 1. 总体架构

系统采用 **Thin Client, Fat Local Server** 架构。

```mermaid
flowchart LR
    A[Obsidian Plugin<br/>TypeScript / Obsidian DOM<br/>Claudian-style Chat UI] -->|HTTP / Streaming| B[Local API Server<br/>Python / FastAPI]

    B --> C[Sync Engine<br/>Hash / Diff / Chunk]
    B --> D[Storage Engine]
    B --> E[Retrieval Engine<br/>Hybrid RAG]
    B --> F[Agent Workflow<br/>LangGraph]
    B --> G[Evaluation & Trace]
    B --> H[Planning Asset Engine<br/>Project / Outline / Arc / Beat]

    H --> H1[Obsidian Markdown<br/>world / outline / arcs / beats]
    H --> H2[Planning Asset Parser]
    H2 --> D

    D --> D1[SQLite<br/>files / chunks / entities / facts / graph / planning_assets / proposals]
    D --> D2[SQLite FTS5<br/>keyword / BM25]
    D --> D3[ChromaDB / FAISS<br/>vector index]

    E --> D1
    E --> D2
    E --> D3

    F --> H
    F --> E
    F --> G
    F -->|Patch / Tool Actions / Text / Proposal| A
```

> 当前实现说明：MVP 插件未引入 React/Svelte，而是使用 Obsidian 原生 DOM API，并大量参考 Claudian 的聊天壳、write/edit 工具块与授权交互。后端仍是 NovelForge 自有 FastAPI 服务。

### 1.1 前后端分工

#### Obsidian 插件端负责

- 监听文件变化；
- 读取当前文件、选区、光标位置；
- 获取 Obsidian metadata cache；
- 维护脏文件队列；
- 展示项目初始化向导、规划资产索引、章节目标、场景列表和 proposal；
- 展示授权、冲突、候选实体、proposal、成本估算；
- 展示 AI 输出、证据、风险提示；
- 将后端返回的 patch 或工具化 actions 安全写入编辑器。

#### Python 本地服务负责

- 文件 hash、chunk diff、索引同步；
- Markdown 规划资产解析、索引和派生关系维护；
- SQLite 图谱、事实、实体、mention 管理；
- SQLite planning_assets / planning_edges 管理；
- SQLite FTS5 关键词检索；
- ChromaDB / FAISS 向量检索；
- Hybrid RAG 检索与 rerank；
- LangGraph Agent workflow；
- 成本预算、工具权限、trace 记录；
- 生成、审校、吃书检查；
- 生成 patch、工具化 actions 与 proposal。

---

## 2. 核心设计原则

### 2.1 作者正文优先

系统不能为了图谱完整性破坏正文可读性。

因此：

- 内部实体识别可以密集；
- 正文写回的 `[[ ]]` 必须克制；
- 默认只标核心实体、新实体、状态变化实体；
- 同一场景同一实体默认只标首次；
- 支持一键移除 AI 自动标注；
- 所有 AI 写入必须以 patch、Write/Edit 工具 action 或 proposal 形式返回，由前端控制应用。

---

### 2.2 证据优先，而不是模型自信优先

所有涉及设定、人物状态、物品归属、身份暴露、能力获得、时间线的回答或生成，都应尽量绑定证据。

系统输出应尽量区分：

```text
明确来自原文 / 设定文件
来自用户确认事实
来自 AI 推断
本次生成中新引入
不确定
```

对于高风险内容，不应只给结果，还应给出证据来源、置信度和潜在冲突。

---

### 2.3 Hybrid RAG，而不是单纯向量检索

网文场景中有大量专名、别名、招式、法宝、地名、势力名、章节名。单靠向量检索不稳定。

因此检索层必须采用三路召回：

```text
Graph Retrieval：实体、mention、关系、事实、时间线、规划资产
Keyword Retrieval：SQLite FTS5 / BM25 精确文本召回
Vector Retrieval：ChromaDB / FAISS 语义相似召回
```

三路召回合并后再进行 rerank 和 context packing。

---

### 2.4 Agent 可以灵活，但必须被 Workflow 约束

系统不采用完全自由的 Agent，也不采用完全固定的一条链。

推荐模式：

```text
Workflow 控制流程、安全、成本、写入权限
Agent 负责理解开放任务、制定计划、调用受控工具
系统代码负责数据库写入、patch 应用和状态变更
```

简化理解：

```text
Agent 负责想
Workflow 负责批
系统代码负责写
用户负责最终确认
```

---

### 2.5 新设定先 proposal，不直接污染主库

AI 生成或抽取的新实体、新事实、新关系、新别名，不应直接进入正式库。

默认流程：

```text
AI 发现 / 生成
→ proposal
→ 自动低风险接纳或用户确认
→ 正式写入 entities / facts / edges
```

这能避免 AI 随手编出的内容污染长期设定。

---

### 2.6 Trace 与评估是核心功能，不是后期再补

每次 AI 请求都应该留下：

- 用户输入；
- 当前文件与光标位置；
- 识别出的实体；
- 检索命中的 chunks / facts / mentions；
- 检索命中的 planning assets / planning edges；
- rerank 分数；
- context packing 内容摘要；
- 调用模型次数与 token；
- Agent 工具调用链；
- 生成文本；
- reviewer 结果；
- patch；
- proposal；
- 成本估算。

否则系统后期很难调试。

---

## 3. 长篇规划资产层设计

百万字级网文不能只依赖“当前上下文 + 临场 prompt”生成。系统需要把长篇小说拆成可维护、可检索、可审校、可逐级下钻的规划资产，让每次生成都能被上游意图约束。

推荐主干流程：

```text
世界观设定
→ 系列大纲
→ 卷大纲
→ 主要人物弧光
→ 分卷情节线
→ 章节目标
→ 场景列表
→ 场景 beat
→ 段落生成
```

这不是硬闸门，而是软约束主干：

- 作者可以跳层写作、即兴创作或直接改正文；
- 系统会优先使用上游规划资产提高检索、规划、审校和生成质量；
- 当缺少上游规划时，Agent 可以提示补全，也可以先生成草案；
- 当正文偏离规划时，系统不应强行阻止，而应生成 warning、reconcile 建议或 proposal。

### 3.1 规划资产类型

规划资产是正文之外的长期创作材料。它们默认以 Markdown 文件存在，同时被后端解析为可检索的结构化索引。

核心类型：

```text
project：作品设定主页和创作说明
world：世界观、力量体系、地图、势力、规则、禁忌
series_outline：全书主线、主题、终局、核心卖点
volume_outline：每卷目标、冲突、高潮、反转、阶段性爽点
character_arc：主要人物欲望、误信、成长、堕落、关系变化
plotline：主线、支线、伏笔线、感情线、反派线、资源线
chapter_goal：每章目标、信息增量、爽点、悬念、出场人物
scene_list：章节内场景顺序、地点、视角、冲突和转场
scene_beat：场景内动作、情绪、信息、转折和钩子
draft_chunk：最终正文段落或 chunk
```

### 3.2 Markdown 优先原则

规划资产第一版采用 Markdown 优先，而不是数据库优先。

原因：

- 作者能直接在 Obsidian 中阅读、编辑、移动和双链；
- Agent 可以通过现有 `@文件` 上下文和 write/edit action 与用户协作；
- SQLite、FTS5、向量库和 Graph 都作为派生索引，不和作者争夺事实源；
- 即使后端索引损坏，Markdown 规划资产仍然可用。

推荐 frontmatter 只用于系统模板、Agent 辅助维护和高级用户显式控制。普通作者不应被要求手动维护复杂 frontmatter；日常写作优先使用 Obsidian 原生 `[[双链]]` 表达实体和设定引用。

```yaml
nf_type: chapter_goal
project: 诡道长生
volume: 第01卷
chapter: 001
status: draft
parents:
  - 02_大纲/卷纲/第01卷.md
related_plotlines:
  - 主线_长生骗局
target_words: 3000
risk: medium
```

`nf_type` 是规划资产索引入口。正文文件也可以有 `nf_type: draft_chunk`，方便把正文和章节目标、场景列表、beat 关联起来。`parents` 和 `related_plotlines` 是可选增强，不是作者必须维护的字段。实体关联优先从规划文件和正文中的 `[[ ]]` 提取，后续再由 Agent / LLM 建议补全少量双链或结构化 metadata。

卷、章、场景和 beat 编号应优先从 frontmatter 读取；缺失时，系统会从路径和标题中的常见模式兜底解析，例如 `第01卷`、`第001章`、`场景01`、`beat01`。场景列表通常表示整章场景列表，不要求维护 `scene` 字段。

### 3.3 项目初始化骨架

新增项目初始化功能：

```text
NovelForge: Initialize Novel Settings
```

初始化不应一次性创建大量空章节，而是创建规划骨架，并提示用户补全关键问题。项目初始化属于固定模板低风险操作，第一阶段由插件端直接创建缺失目录和 Markdown 模板；已有路径必须跳过，不覆盖。

默认设定目录建议写入当前 Obsidian vault 根目录：

```text
作品设定主页.md
00_作品/创作说明.md
01_世界观/世界观总览.md
01_世界观/力量体系.md
01_世界观/势力与地图.md
02_大纲/系列大纲.md
02_大纲/卷纲/第01卷.md
02_大纲/情节线/主线.md
03_人物/主要人物弧光.md
03_人物/角色卡/主角.md
04_章节规划/第01卷/章节目标索引.md
正文/第01卷/
06_提案与变更/待确认.md
```

模板文件中应包含待补充问题，而不是空文件。例如：

```text
世界观总览：
- 这个世界最核心的冲突是什么？
- 普通人、强者、统治者分别受什么规则约束？
- 哪些规则绝不能被随意打破？

系列大纲：
- 主角最终要抵达哪里？
- 全书最大的秘密是什么？
- 前 30 万字、60 万字、100 万字分别完成什么阶段目标？

人物弧光：
- 角色最强烈的欲望是什么？
- 角色一开始相信的错误观念是什么？
- 哪些事件会改变他？
```

### 3.4 从规划到正文的使用方式

段落生成不应直接从“用户说一句话”开始，而应尽量从当前写作位置向上回溯规划资产：

```text
当前 beat
→ 当前场景目标
→ 当前章节目标
→ 相关人物弧光
→ 相关情节线
→ 所属卷纲
→ 世界观硬规则
→ 前文事实和最近正文
→ 段落生成
```

用户可以直接和 Agent 协作规划：

```text
帮我完善 @01_世界观/力量体系.md，让它更适合升级流网文。
根据 @02_大纲/系列大纲.md 生成第 1 卷卷纲。
把 @02_大纲/卷纲/第01卷.md 拆成 30 个章节目标。
根据第 12 章目标生成场景列表。
把这个场景列表拆成 beat。
根据第 3 个 beat 写 800 字正文。
检查第 15 章是否偏离人物弧光。
```

高风险规划变更不直接覆盖。例如：

```text
修改世界观硬规则
改变主线终局
重写人物长期弧光
覆盖已确认卷纲
回改已写正文事实
```

这些应进入 proposal 或至少要求用户明确授权。

---

## 4. Obsidian 插件端设计

### 4.1 文件变化监听

插件端维护两层脏队列。

#### 4.1.1 LiveDirtyQueue

由编辑器实时变化触发：

```ts
app.workspace.on("editor-change", ...)
```

用途：

- 标记用户正在编辑；
- UI 显示“当前文件未同步”；
- 不立即请求后端；
- 不触发大模型；
- 不触发向量化。

目标：保证码字过程零延迟。

#### 4.1.2 IndexedDirtyQueue

由 Obsidian metadata cache 变化触发：

```ts
app.metadataCache.on("changed", ...)
```

用途：

- 说明 Obsidian 已重新解析该文件；
- 可以读取 links、headings、frontmatter；
- 加入待同步队列；
- 被 `/sync/plan` 或 `/generate` 消费。

还需要监听：

```ts
app.vault.on("rename", ...)
app.vault.on("delete", ...)
app.vault.on("modify", ...)
```

---

### 4.2 请求上下文

前端不应只发送 prompt。一次 AI 请求建议包含：

```json
{
  "vault_id": "local_vault_hash",
  "request_id": "uuid",
  "current_file": "第一卷/第10章.md",
  "cursor_position": {
    "line": 120,
    "ch": 8
  },
  "selection": "用户选中文本，可为空",
  "nearby_text": "光标附近若干段上下文",
  "dirty_files": [
    "第一卷/第8章.md",
    "第一卷/第10章.md"
  ],
  "obsidian_cache": {
    "links": ["萧炎", "异火"],
    "headings": ["第三节 火焰异变"],
    "tags": [],
    "frontmatter": {}
  },
  "planning_context_hint": {
    "project": "斗破苍穹同人",
    "volume": "第01卷",
    "chapter_goal_file": "04_章节规划/第01卷/第10章.md",
    "scene_beat_file": "04_章节规划/第01卷/第10章_场景03.md"
  },
  "user_prompt": "主角遇到萧炎，接下来怎么写？",
  "mode": "continue",
  "write_policy": {
    "allow_patch": true,
    "allow_new_entity_proposal": true,
    "allow_fact_update_proposal": true,
    "link_density": "light"
  }
}
```

---

### 4.3 成本透明授权

采用两阶段请求：

```mermaid
sequenceDiagram
    participant U as 用户
    participant P as Obsidian Plugin
    participant S as Python Server

    U->>P: 输入写作请求
    P->>S: POST /sync/plan
    S->>S: hash diff / chunk diff / token 估算
    S-->>P: 同步计划 + 检索计划 + 预计成本
    P->>U: 展示授权弹窗
    U->>P: 同意
    P->>S: POST /generate
    S-->>P: 生成文本 / patch / proposal / warnings
```

`/sync/plan` 不应调用高成本大模型。它只做：

- 文件 hash 对比；
- chunk diff；
- 需要重嵌入的 chunk 数量估算；
- 本次可能使用的检索范围；
- 本次可能调用的模型等级；
- token 和费用估算；
- 风险等级估算。

授权弹窗示例：

```text
检测到 2 个未同步文件。
实际变更文件：1 个。
预计更新 chunk：12 个。
预计向量化成本：约 0.003 元。
预计本次续写成本：约 0.02 元。
风险等级：中。
原因：本次会引入新剧情，并可能产生新实体 proposal。

是否继续？
```

---

### 4.4 编辑器写入策略

后端不直接写 Obsidian 文件，只返回 patch。

前端负责：

1. 校验 patch 对应的文件版本；
2. 检查当前文件是否又被用户修改；
3. 若无冲突，应用 patch；
4. 若有冲突，展示 diff；
5. 用户确认后应用或放弃。

推荐 patch 格式：

```json
{
  "patch_id": "uuid",
  "target_file": "第一卷/第10章.md",
  "base_content_hash": "sha256...",
  "operations": [
    {
      "type": "insert",
      "line": 120,
      "ch": 8,
      "text": "..."
    }
  ],
  "warnings": [],
  "link_density": "light"
}
```

对于 streaming 输出，不建议逐 token 写编辑器。

推荐：

```text
每 300～800ms 聚合一次流式文本
→ 更新临时 AI 占位块
→ 完成后生成最终 patch
→ 用户确认或自动应用
```

---

## 5. 后端 API 设计

### 5.1 基础接口

```text
GET  /health
POST /project/init/plan
POST /sync/plan
POST /sync/apply
POST /retrieve/context
POST /retrieve/planning-context
POST /generate
POST /rewrite
POST /qa
POST /check-consistency
POST /planning/expand
POST /planning/reconcile
POST /entities/confirm
POST /proposals/list
POST /proposals/accept
POST /proposals/reject
POST /trace/get
POST /eval/run
```

### 5.2 接口职责

| 接口 | 作用 |
|---|---|
| `/health` | 本地服务健康检查 |
| `/project/init/plan` | 后续可选：生成模型定制的小说项目初始化计划 |
| `/sync/plan` | 计算同步计划、成本、风险 |
| `/sync/apply` | 执行索引同步 |
| `/retrieve/context` | 调试用，查看 RAG 召回上下文 |
| `/retrieve/planning-context` | 调试用，查看当前章节 / 场景 / beat 关联的规划上下文 |
| `/generate` | 续写、正文生成 |
| `/rewrite` | 改写选中文本 |
| `/qa` | 设定问答 |
| `/check-consistency` | 吃书检查 |
| `/planning/expand` | 将上游规划资产拆解为下游资产，如卷纲拆章节目标、场景拆 beat |
| `/planning/reconcile` | 对比正文与规划资产，生成偏离报告、更新建议或 proposal |
| `/entities/confirm` | 作者确认实体、别名 |
| `/proposals/list` | 查看待确认 proposal |
| `/proposals/accept` | 接纳 proposal 写入正式库 |
| `/proposals/reject` | 拒绝 proposal |
| `/trace/get` | 查看某次请求 trace |
| `/eval/run` | 运行 RAG / Agent 评估集 |

第一阶段可以不立刻实现这些规划专用接口，而是先复用 `/agent/chat`：

```text
用户请求初始化 / 拆解 / 补全规划资产
→ /agent/chat
→ create_folder / create_file / modify_file actions
→ 插件展示 diff
→ 用户授权后写入 Markdown
→ 后续 sync 时进入 planning_assets / planning_edges 索引
```

---

## 6. 数据模型设计

MVP 不建议只用 `Entity` 和 `Relation` 两张表。建议使用以下最小增强模型。

---

### 6.1 files

```sql
CREATE TABLE files (
    id INTEGER PRIMARY KEY,
    path TEXT UNIQUE NOT NULL,
    title TEXT,
    file_type TEXT,
    mtime REAL,
    content_hash TEXT,
    is_deleted INTEGER DEFAULT 0,
    created_at TEXT,
    updated_at TEXT
);
```

`file_type` 可选：

```text
chapter
character
location
item
organization
outline
note
draft
unknown
```

---

### 6.2 chunks

```sql
CREATE TABLE chunks (
    id INTEGER PRIMARY KEY,
    file_id INTEGER NOT NULL,
    heading TEXT,
    block_id TEXT,
    start_line INTEGER,
    end_line INTEGER,
    text TEXT NOT NULL,
    text_hash TEXT NOT NULL,
    volume_no INTEGER,
    chapter_no INTEGER,
    scene_no INTEGER,
    story_time TEXT,
    source_type TEXT DEFAULT 'author_text',
    created_at TEXT,
    updated_at TEXT,
    FOREIGN KEY(file_id) REFERENCES files(id)
);
```

`source_type` 可选：

```text
author_text
ai_generated
outline
lore_note
imported
unknown
```

Chunk 边界优先级：

1. Markdown heading；
2. 场景分隔符；
3. 空行段落；
4. token 长度兜底切分。

---

### 6.3 entities

```sql
CREATE TABLE entities (
    id INTEGER PRIMARY KEY,
    canonical_name TEXT UNIQUE NOT NULL,
    entity_type TEXT,
    source_file_id INTEGER,
    importance_score REAL DEFAULT 0,
    lifecycle_status TEXT DEFAULT 'active',
    created_by TEXT,
    created_at TEXT,
    updated_at TEXT
);
```

`entity_type` 可选：

```text
character
place
item
organization
skill
event
concept
species
title
unknown
```

---

### 6.4 entity_aliases

不要只把别名塞进 `aliases_json`。建议单独建表，便于查询和消歧。

```sql
CREATE TABLE entity_aliases (
    id INTEGER PRIMARY KEY,
    entity_id INTEGER NOT NULL,
    alias TEXT NOT NULL,
    alias_type TEXT,
    confidence REAL DEFAULT 1.0,
    source_type TEXT,
    created_at TEXT,
    updated_at TEXT,
    UNIQUE(entity_id, alias),
    FOREIGN KEY(entity_id) REFERENCES entities(id)
);
```

`alias_type` 可选：

```text
nickname
title
former_name
identity
misspelling
abbreviation
plain_alias
```

---

### 6.5 mentions

```sql
CREATE TABLE mentions (
    id INTEGER PRIMARY KEY,
    entity_id INTEGER,
    chunk_id INTEGER NOT NULL,
    surface_text TEXT NOT NULL,
    start_offset INTEGER,
    end_offset INTEGER,
    mention_type TEXT,
    confidence REAL,
    resolution_status TEXT DEFAULT 'resolved',
    created_at TEXT,
    FOREIGN KEY(entity_id) REFERENCES entities(id),
    FOREIGN KEY(chunk_id) REFERENCES chunks(id)
);
```

`mention_type` 可选：

```text
wikilink
alias
plain_text
frontmatter
filename
llm_detected
```

`resolution_status` 可选：

```text
resolved
ambiguous
candidate
rejected
```

---

### 6.6 edges

```sql
CREATE TABLE edges (
    id INTEGER PRIMARY KEY,
    source_entity_id INTEGER NOT NULL,
    target_entity_id INTEGER NOT NULL,
    relation_type TEXT,
    evidence_chunk_id INTEGER,
    weight REAL DEFAULT 1.0,
    source_type TEXT,
    confidence REAL DEFAULT 1.0,
    valid_from_chunk_id INTEGER,
    valid_to_chunk_id INTEGER,
    created_by TEXT,
    created_at TEXT,
    updated_at TEXT,
    FOREIGN KEY(source_entity_id) REFERENCES entities(id),
    FOREIGN KEY(target_entity_id) REFERENCES entities(id),
    FOREIGN KEY(evidence_chunk_id) REFERENCES chunks(id)
);
```

`source_type` 可选：

```text
obsidian_link
same_chunk_cooccurrence
same_scene_cooccurrence
llm_inferred
user_confirmed
system_generated
```

MVP 先做：

- 双链关系；
- 同 chunk 共现；
- 同场景共现；
- 文件引用关系；
- 用户确认关系。

LLM 抽取复杂关系只作为增强，不作为初始强依赖。

---

### 6.7 facts

facts 是吃书检查的核心。不要只存 `predicate + value`，要支持时间、证据、知情者和真假状态。

```sql
CREATE TABLE facts (
    id INTEGER PRIMARY KEY,
    subject_entity_id INTEGER NOT NULL,
    predicate TEXT NOT NULL,
    object_entity_id INTEGER,
    value_text TEXT,
    value_type TEXT,
    truth_status TEXT DEFAULT 'true',
    valid_from_chunk_id INTEGER,
    valid_to_chunk_id INTEGER,
    known_by_entity_ids_json TEXT,
    evidence_chunk_id INTEGER,
    evidence_span_json TEXT,
    source_type TEXT,
    confidence REAL,
    status TEXT DEFAULT 'active',
    created_by TEXT,
    created_at TEXT,
    updated_at TEXT,
    FOREIGN KEY(subject_entity_id) REFERENCES entities(id),
    FOREIGN KEY(object_entity_id) REFERENCES entities(id),
    FOREIGN KEY(evidence_chunk_id) REFERENCES chunks(id)
);
```

`truth_status` 可选：

```text
true
false
rumor
belief
unknown
contradicted
```

`status` 可选：

```text
active
outdated
contradicted
uncertain
pending_confirmation
```

需要重点支持的事实类型：

```text
alive_status
location
belongs_to
owns
has_skill
knows_secret
relationship
identity
rank
injury_status
event_result
promise
restriction
```

---

### 6.8 proposals

AI 生成的新实体、新事实、新关系、新别名先进入 proposal。

```sql
CREATE TABLE proposals (
    id INTEGER PRIMARY KEY,
    proposal_type TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    evidence_chunk_id INTEGER,
    generated_from_request_id TEXT,
    confidence REAL,
    risk_level TEXT,
    status TEXT DEFAULT 'pending',
    created_at TEXT,
    updated_at TEXT,
    FOREIGN KEY(evidence_chunk_id) REFERENCES chunks(id)
);
```

`proposal_type` 可选：

```text
new_entity
new_alias
new_fact
fact_update
new_relation
relation_update
link_annotation
```

`status` 可选：

```text
pending
accepted
rejected
auto_accepted_low_risk
superseded
```

---

### 6.9 planning_assets

规划资产表用于索引 Markdown 中的世界观、大纲、人物弧光、情节线、章节目标、场景列表和 beat。Markdown 文件仍是主事实源，数据库只做检索和关联。

```sql
CREATE TABLE planning_assets (
    id INTEGER PRIMARY KEY,
    file_id INTEGER NOT NULL,
    asset_type TEXT NOT NULL,
    title TEXT NOT NULL,
    status TEXT DEFAULT 'draft',
    project_name TEXT,
    volume_no INTEGER,
    chapter_no INTEGER,
    scene_no INTEGER,
    beat_no INTEGER,
    summary TEXT,
    content_hash TEXT NOT NULL,
    metadata_json TEXT,
    created_at TEXT,
    updated_at TEXT,
    FOREIGN KEY(file_id) REFERENCES files(id)
);
```

`asset_type` 可选：

```text
project
world
series_outline
volume_outline
character_arc
plotline
chapter_goal
scene_list
scene_beat
draft_chunk
unknown
```

`status` 可选：

```text
draft
active
confirmed
outdated
needs_review
superseded
```

---

### 6.10 planning_edges

规划资产之间需要形成一张叙事规划图，用来支持从世界观到正文的逐层约束和回溯。

```sql
CREATE TABLE planning_edges (
    id INTEGER PRIMARY KEY,
    source_asset_id INTEGER,
    target_asset_id INTEGER,
    source_entity_id INTEGER,
    target_entity_id INTEGER,
    relation_type TEXT NOT NULL,
    evidence_chunk_id INTEGER,
    weight REAL DEFAULT 1.0,
    confidence REAL DEFAULT 1.0,
    source_type TEXT,
    created_at TEXT,
    updated_at TEXT,
    FOREIGN KEY(source_asset_id) REFERENCES planning_assets(id),
    FOREIGN KEY(target_asset_id) REFERENCES planning_assets(id),
    FOREIGN KEY(source_entity_id) REFERENCES entities(id),
    FOREIGN KEY(target_entity_id) REFERENCES entities(id),
    FOREIGN KEY(evidence_chunk_id) REFERENCES chunks(id)
);
```

`relation_type` 可选：

```text
derives_from
constrains
fulfills
foreshadows
resolves
involves_entity
updates_fact
advances_arc
advances_plotline
contradicts
```

典型用途：

```text
章节目标 derives_from 卷纲
场景列表 fulfills 章节目标
场景 beat derives_from 场景列表
正文 chunk fulfills 场景 beat
章节 advances_arc 人物弧光
章节 advances_plotline 情节线
世界观硬规则 constrains 场景 beat / 正文 chunk
```

---

### 6.11 request_traces

```sql
CREATE TABLE request_traces (
    id TEXT PRIMARY KEY,
    request_json TEXT,
    plan_json TEXT,
    retrieval_trace_json TEXT,
    planning_context_json TEXT,
    context_pack_json TEXT,
    agent_trace_json TEXT,
    generation_json TEXT,
    review_json TEXT,
    patch_json TEXT,
    proposal_ids_json TEXT,
    token_usage_json TEXT,
    cost_estimate_json TEXT,
    created_at TEXT
);
```

---

### 6.12 FTS5 表

用于关键词检索和 BM25。

```sql
CREATE VIRTUAL TABLE chunks_fts USING fts5(
    text UNINDEXED,
    file_path UNINDEXED,
    heading,
    entity_names,
    planning_title,
    search_text,
    tokenize='unicode61'
);
```

索引同步时维护：

- chunk text；
- 文件路径；
- heading；
- 命中的实体名和别名；
- 规划资产标题；
- 连续中文的 2/3 字 n-gram 增强 token。

---

## 7. 同步与索引方案

### 7.1 同步流程

```text
1. 前端发送 dirty_files
2. 后端读取文件内容
3. 计算 file_hash
4. 未变化文件跳过
5. 已变化文件做 chunking
6. 计算 chunk_hash
7. 新增 / 修改 / 删除 chunk
8. 更新 SQLite chunks
9. 更新 FTS5
10. 解析 frontmatter / headings / wikilinks 中的 planning asset metadata
11. 更新 planning_assets / planning_edges
12. 更新 mentions / entities / edges
13. 更新 ChromaDB 向量索引
14. 记录 sync trace
```

---

### 7.2 Hash 策略

必须使用两层 hash：

```text
file_hash：判断文件整体是否变化
chunk_hash：判断某个 chunk 是否需要重建索引和向量
```

避免作者改一个标点就重嵌入整章。

---

### 7.3 改名与删除

#### 文件改名

```text
Obsidian rename event
→ files.path 更新
→ chunks 关联不变
→ Chroma metadata file_path 更新
→ FTS file_path 更新
```

#### 文件删除

不建议立即硬删除。

```text
is_deleted = 1
→ 对应 chunks 标记不可检索
→ Chroma 向量删除或禁用
→ 保留 tombstone 便于恢复和调试
```

---

## 8. Entity Linking 设计

Entity Linking 是 GraphRAG 的入口，必须分层处理。

### 8.1 三阶段流程

```text
Mention Detection
→ Entity Resolution
→ Confidence / Confirmation
```

#### Mention Detection

候选来源：

```text
1. Obsidian [[双链]]
2. 文件名
3. 正文 / 规划文件正文中的已知实体名和 alias
4. headings
5. 已知实体 canonical_name
6. 已知 alias
7. prompt 中专名
8. LLM 低置信抽取
9. frontmatter（仅作为模板 / Agent 辅助 metadata）
```

#### Entity Resolution

匹配优先级：

```text
1. wikilink exact match
2. canonical_name exact match
3. alias exact match
4. file title match
5. 当前章节高频实体
6. 语境相似度
7. LLM disambiguation
```

#### Confidence / Confirmation

```text
confidence >= 0.85：自动 resolved
0.55 <= confidence < 0.85：ambiguous，进入候选或 UI 确认
confidence < 0.55：candidate，不进入正式实体图
```

---

### 8.2 指代消解

中文小说常见指代：

```text
他
她
少年
少女
老者
黑衣人
师尊
那人
对方
```

MVP 不建议做复杂全局指代消解，但可以做局部启发式：

```text
1. 只在当前段落 / 相邻段落内尝试
2. 优先最近出现的人物实体
3. 对话段落内结合说话人
4. 低置信不写正式 mention
```

---

### 8.3 新实体发现

新实体不要直接进入 entities，而是进入 proposals。

例如 AI 发现：

```text
焚天九转
```

生成 proposal：

```json
{
  "proposal_type": "new_entity",
  "payload": {
    "canonical_name": "焚天九转",
    "entity_type": "skill",
    "source": "generated_text"
  },
  "confidence": 0.74,
  "risk_level": "medium",
  "status": "pending"
}
```

---

## 9. Hybrid GraphRAG 设计

### 9.1 总体流程

```mermaid
flowchart TD
    A[User Request] --> B[Request Understanding]
    B --> C[Entity Linking]
    C --> D1[Graph Retrieval]
    C --> D2[Keyword Retrieval / FTS5]
    C --> D3[Vector Retrieval]
    D1 --> E[Merge Candidates]
    D2 --> E
    D3 --> E
    E --> F[Rerank]
    F --> G[Context Packing]
    G --> H[Writer / QA / Checker]
    H --> I[Reviewer]
    I --> J[Patch / Answer / Proposal]
```

---

### 9.2 Request Understanding

识别：

```text
任务类型：续写 / 改写 / 问答 / 吃书检查 / 大纲 / 整理设定
是否写入：是 / 否
风险等级：低 / 中 / 高
当前叙事位置：卷、章、场景、光标
是否允许引入新设定
是否需要严格遵守原设定
```

输出示例：

```json
{
  "primary_task": "continue_writing",
  "subtasks": [
    "retrieve_lore",
    "check_consistency",
    "apply_style_constraint",
    "auto_link",
    "build_patch"
  ],
  "risk_level": "medium",
  "write_permission": "propose_patch",
  "narrative_position": {
    "file_path": "第一卷/第10章.md",
    "chapter_no": 10,
    "cursor_line": 120
  }
}
```

---

### 9.3 Graph Retrieval

从 SQLite 查询：

```text
1. 核心实体 profile
2. 核心实体 mentions
3. 一跳关系
4. 高权重共现实体
5. 当前章节前的 active facts
6. 与当前实体相关的事件
7. 用户确认过的设定
8. 当前章节目标
9. 当前场景列表
10. 当前 scene beat
11. 相关人物弧光
12. 相关情节线
13. 所属卷纲和系列大纲
14. 世界观硬规则
15. 未回收伏笔和开放问题
```

注意：

- 默认只做一跳扩展；
- 二跳必须有强理由；
- 对主角、核心势力等高度节点做惩罚；
- 不拿未来章节事实污染当前章节。
- 规划资产按照当前写作位置向上回溯，优先当前 beat、场景和章节目标，再扩展到卷纲和世界观；
- 若规划资产与正文事实冲突，不能直接覆盖事实，应进入 warning 或 PlanReconcileGraph。

---

### 9.4 Keyword Retrieval

使用 FTS5 / BM25 查询：

```text
canonical_name
aliases
prompt keywords
用户选区关键词
章节标题
物品名
功法名
地点名
```

适合解决：

```text
某个专名上次出现在哪？
某个招式第一次出现在哪？
某个物品属于谁？
某句原文有没有写过？
```

---

### 9.5 Vector Retrieval

使用 ChromaDB / FAISS 查询：

```text
语义相似剧情
风格相近片段
类似场景
类似冲突
类似情绪氛围
```

向量库 metadata 必须绑定 SQLite 主键：

```json
{
  "chunk_id": 123,
  "file_id": 45,
  "file_path": "第一卷/第10章.md",
  "heading": "第三节 火焰异变",
  "entity_ids": ["1", "18", "44"],
  "entity_names": ["萧炎", "异火", "骨灵冷火"],
  "volume_no": 1,
  "chapter_no": 10,
  "scene_no": 3,
  "text_hash": "sha256..."
}
```

---

### 9.6 Rerank

建议使用可解释打分。

```text
score =
  0.30 * entity_match_score
+ 0.20 * lexical_match_score
+ 0.20 * vector_score
+ 0.10 * chapter_distance_score
+ 0.10 * evidence_quality_score
+ 0.10 * user_confirmed_score
- 0.20 * stale_or_future_penalty
- 0.10 * high_degree_noise_penalty
```

每个候选 chunk 保留 reasons：

```json
{
  "chunk_id": 123,
  "score": 0.82,
  "reasons": [
    "matched_entity: 萧炎",
    "matched_alias: 炎帝",
    "same_volume",
    "wikilink_evidence",
    "high_bm25_score"
  ]
}
```

---

### 9.7 Context Packing

最终上下文建议分块：

```text
A. 当前写作上下文
- 当前章节片段
- 光标前后文本
- 选中文本

B. 硬设定
- active facts
- 人物状态
- 所属势力
- 能力
- 物品归属
- 知情状态

C. 叙事规划
- 当前 beat
- 当前场景目标
- 当前章节目标
- 相关人物弧光
- 相关情节线
- 所属卷纲
- 世界观硬规则
- 未回收伏笔

D. 原文证据
- 高分 chunks
- 保留章节、文件、行号或 chunk_id

E. 风格参考
- 当前章或最近章节风格片段

F. 用户指令
- prompt
- 写作模式
- 禁止项
- 标注密度

G. 不确定性
- 模糊实体
- 冲突事实
- 未确认 proposal
- 规划与正文偏离
```

---

## 10. 事实时间线与吃书检查

### 10.1 当前叙事位置

任何检索和检查都应绑定当前位置：

```json
{
  "file_path": "第一卷/第10章.md",
  "volume_no": 1,
  "chapter_no": 10,
  "scene_no": 3,
  "cursor_line": 120
}
```

---

### 10.2 时间线规则

生成第 10 章时，默认只能使用：

```text
valid_from <= 第10章当前位置
且 valid_to 为空或 valid_to >= 第10章当前位置
```

如果用户明确要求“基于后续设定回改前文”，才允许使用未来设定，但必须提示风险。

---

### 10.3 角色知情状态

小说中要区分：

```text
事实为真
角色知道
读者知道
其他角色误以为
```

例如：

```text
主角真实身份是 A。
女主直到第 80 章才知道。
反派第 50 章误以为主角已经死亡。
```

这类信息应通过 `known_by_entity_ids_json` 或更细的 knowledge 表维护。

MVP 可以先在 facts 中用 JSON 简化实现。

---

### 10.4 吃书检查流程

```text
Input Text
→ Entity Linking
→ Fact Retrieval
→ Evidence Retrieval
→ Claim Extraction
→ Conflict Detection
→ Structured Report
```

输出示例：

```json
{
  "status": "conflict",
  "conflicts": [
    {
      "generated_text": "萧炎第一次见到骨灵冷火",
      "conflict_fact": "萧炎在第8章已见过骨灵冷火",
      "evidence_chunk_id": 812,
      "severity": "high",
      "suggestion": "改成：萧炎再次感受到骨灵冷火的气息"
    }
  ],
  "uncertain_items": [
    {
      "text": "焚天九转",
      "reason": "疑似新功法，但未在设定库中找到"
    }
  ]
}
```

---

## 11. Agent Workflow 设计

### 11.1 总体编排

```mermaid
flowchart TD
    A[User Request] --> B[Sync / Cost Gate]
    B --> C[Request Planner]
    C --> D[Workflow Selector]

    D --> D1[ChatGraph]
    D --> D2[LoreQAGraph]
    D --> D3[ContinueWritingGraph]
    D --> D4[RewriteGraph]
    D --> D5[OutlineGraph]
    D --> D6[ConsistencyCheckGraph]
    D --> D7[FreeAgentGraph]
    D --> D8[ProjectInitGraph]
    D --> D9[PlanningGraphs<br/>World / Series / Volume / Arc / Plotline / Chapter / Scene / Beat]
    D --> D10[ParagraphGenerationGraph]
    D --> D11[PlanReconcileGraph]

    D1 --> Z[Response Builder]
    D2 --> Z
    D3 --> Z
    D4 --> Z
    D5 --> Z
    D6 --> Z
    D7 --> Z
    D8 --> Z
    D9 --> Z
    D10 --> Z
    D11 --> Z

    Z --> Y[Patch / Answer / Proposal / Warning]
```

---

### 11.2 Request Planner

不要只做单标签 intent 分类，而要输出任务计划。

示例：

```json
{
  "primary_task": "continue_writing",
  "subtasks": [
    "retrieve_lore",
    "generate_text",
    "check_grounding",
    "check_consistency",
    "auto_link",
    "build_patch"
  ],
  "risk_level": "medium",
  "allowed_tools": [
    "search_graph",
    "search_fts",
    "search_vector",
    "search_planning_assets",
    "get_planning_context",
    "get_entity_profile",
    "propose_patch"
  ],
  "write_mode": "propose_patch",
  "budget": {
    "max_steps": 6,
    "max_model_calls": 3,
    "max_retrieval_calls": 5,
    "max_context_tokens": 12000
  }
}
```

---

### 11.3 工具权限分级

#### 安全工具

```text
read_current_file
read_selection
get_current_context
search_graph
search_fts
search_vector
get_entity_profile
get_recent_chapters
retrieve_context
search_planning_assets
get_planning_context
get_parent_planning_assets
```

#### 受控工具

```text
propose_patch
propose_new_entity
propose_new_fact
propose_fact_update
propose_link_annotations
propose_planning_asset
propose_planning_update
```

#### 危险工具

```text
write_file
delete_file
update_entity
delete_entity
bulk_reindex
overwrite_fact
```

MVP 阶段 Agent 不允许直接调用危险工具。

危险操作只能由：

```text
Workflow
→ 用户确认
→ 系统代码
```

执行。

---

### 11.4 Agent 运行预算

每次 Agent 运行必须有硬限制：

```json
{
  "max_steps": 6,
  "max_model_calls": 3,
  "max_retrieval_calls": 5,
  "max_context_tokens": 12000,
  "max_output_tokens": 3000,
  "timeout_seconds": 60,
  "must_cite_evidence_for_facts": true
}
```

超出预算时返回：

```json
{
  "status": "partial_success",
  "reason": "budget_exceeded",
  "result": "...",
  "warnings": [
    "本次未完成完整吃书检查，仅完成基础检索和续写。"
  ]
}
```

---

### 11.4.1 LangGraph 实施规格

LangGraph 作为后端内部编排层，不改变插件和 API 的授权模型。所有 graph 节点只返回 state diff；后端仍不直接写 Obsidian vault，文件变更必须以 patch、`AgentFileAction` 或 proposal 形式返回。

公共 runtime：

```text
WorkflowRuntime
→ provider
→ retriever
→ model
→ max_output_tokens
→ trace_store
```

公共 state 字段约定：

```text
request
runtime
request_plan / route
retrieval_request / retrieval_context
prompt / provider_result / parsed_output
actions / patch / review / proposal_suggestions
warnings / token_usage / response / error
agent_loop_steps / observations / budget_state
```

统一 trace 约定：

```json
{
  "runner": {
    "engine": "langgraph",
    "graph": "GraphName"
  },
  "stages": ["..."],
  "request": {},
  "retrieval_context": {},
  "agent_loop": {
    "task_plan": {},
    "budget": {},
    "steps": [],
    "observations": [],
    "final_decision": {}
  },
  "prompt": [],
  "provider_result": {},
  "response": {}
}
```

当前已迁移的内部 graph：

```text
AgentOrchestratorGraph
SystemGraph
ContinueWritingGraph
PlanningWorkflowGraph
ConsistencyCheckGraph
AgentRouterGraph
AgentChatGraph
RewriteGraph
```

其中 `SystemGraph` 是 `/agent/chat` 的单一对话主入口，负责规则优先 intake、歧义 planner、risk_gate、retrieval、route、response builder 和 trace；`PlanningWorkflowGraph` 承载现有 `/planning/expand` 和 `/planning/reconcile`，并可被 SystemGraph 内部作为受控子图调用；`AgentOrchestratorGraph` 过渡期保留为 `multi_chapter_write` 委托子图；`AgentRouterGraph` 保持 `/agent/route` 兼容和调试用途；`AgentChatGraph` 作为普通聊天子图保持 `AgentChatResponse` 兼容；`RewriteGraph` 保持 `/rewrite` patch 行为兼容；`ConsistencyCheckGraph` 承载事实一致性检查。

Orchestrator 内循环首批白名单工具：

```text
retrieve_context
agent_chat
continue_current_file
planning_expand
planning_reconcile
build_evidence_pack
write_chapter
review_and_coordinate
patch_safety
build_file_action
finish
```

`multi_chapter_write` Phase 1 暂不新增独立 Graph，而是由 `SystemGraph` 委托 `AgentOrchestratorGraph` 逐章执行 `retrieve_context → build_evidence_pack → write_chapter → review_and_coordinate → patch_safety → build_file_action`。其中 `build_evidence_pack` 是确定性证据包装器；`review_and_coordinate` 并行调用 Continuity / PlanningAlignment / Style 三个专职 reviewer，再由规则优先的 Coordinator 决定通过、warning、阻断或最多一次定向返工；`patch_safety` 是规则化写入安全闸。未明确章节数时默认 2 章，显式要求时最多 3 章；章节摘要写入 `draft_chunk` 正文文件 frontmatter 的 `summary` 字段。后续 Phase 3 会统一为 `WritingGraph`。后端仍只返回 `AgentFileAction`，插件端可用现有“本会话始终允许”复用 Write / Edit / CreateFolder 工具级授权。

多 Agent 写作 v1 采用 **Coordinator + 专职 Agent**，不是自由群聊。Writer 只生成草稿；ContinuityReviewer 检查硬事实、时间线、角色状态和知情边界；PlanningAlignmentReviewer 检查章节目标、场景列表和 beat 对齐；StyleReviewer 检查 AI 腔、节奏和视角；Coordinator 汇总结构化报告并生成返工 brief 或聚合 warning。所有中间产物进入 trace 的 `multi_agent.version=writing-v1` 与 `chapter_runs`，普通 `/agent/chat` 响应 schema 不变。

后续完整规划子图仍按同一规范扩展：

```text
ProjectInitGraph
WorldbuildingGraph
SeriesOutlineGraph
VolumeOutlineGraph
CharacterArcGraph
PlotlineGraph
ChapterGoalGraph
ScenePlanningGraph
BeatPlanningGraph
ConsistencyCheckGraph
FreeAgentGraph
```

---

### 11.5 子流程

#### 11.5.1 ChatGraph

适用：

- 普通写作建议；
- 不需要查库；
- 不写入正文。

流程：

```text
Request → Direct Answer
```

---

#### 11.5.2 LoreQAGraph

适用：

```text
萧炎之前出现在哪？
异火设定是什么？
这个势力和主角是什么关系？
```

流程：

```text
Request Understanding
→ Entity Linking
→ Hybrid Retrieval
→ Evidence Packing
→ Answer with Evidence
```

输出：

- 简明回答；
- 涉及实体；
- 证据片段；
- 不确定性说明。

---

#### 11.5.3 ContinueWritingGraph

适用：

- 续写当前章；
- 按当前风格继续；
- 根据指定情节推进。

流程：

```text
Sync Gate
→ Request Planner
→ Planning Context Retrieval
→ 当前 beat / 场景目标 / 章节目标
→ 人物弧光 / 情节线 / 卷纲 / 世界观硬规则
→ Entity Linking
→ Hybrid Retrieval
→ Context Packing
→ Writer
→ Grounding Reviewer
→ Consistency Reviewer
→ Auto Linker
→ Patch Safety Reviewer
→ Proposal Extractor
→ Patch Builder
```

如果缺少 beat 或章节目标，Workflow 不应阻断写作，而是：

```text
1. 使用最近正文和用户 prompt 继续生成；
2. 在 warning 中提示“本次缺少章节目标 / beat 约束”；
3. 可选生成补全章节目标或场景 beat 的 proposal。
```

---

#### 11.5.4 RewriteGraph

适用：

- 改写选中文本；
- 增强爽感；
- 改成热血、压抑、悬疑；
- 扩写或缩写。

流程：

```text
Selection
→ Constraint Extractor
→ Relevant Facts Retrieve
→ Rewriter
→ Fact Preservation Reviewer
→ Auto Linker
→ Patch Builder
```

重点：保持事实不变。

---

#### 11.5.5 OutlineGraph

适用：

- 生成后续十章大纲；
- 梳理人物弧光；
- 规划高潮和反转。

流程：

```text
Request
→ Current Arc Retrieval
→ Conflict / Open Threads Retrieval
→ Planner
→ Optional Consistency Review
→ Outline Output
```

默认不直接写入正文，只输出草案或侧边栏内容。

---

#### 11.5.6 ConsistencyCheckGraph

适用：

- 吃书检查；
- 检查当前章节是否违背前文；
- 检查生成内容是否冲突。

流程：

```text
Input Text
→ Claim Extraction
→ Entity Linking
→ Fact Retrieval
→ Evidence Retrieval
→ Conflict Detector
→ Structured Report
```

---

#### 11.5.7 FreeAgentGraph

适用：

- 用户请求复杂；
- 无法归入固定模式；
- 需要多步查询和规划。

限制：

```text
1. 必须先输出 plan
2. 必须受预算限制
3. 只能调用安全工具和受控工具
4. 不能直接写文件
5. 不能直接修改正式 facts / entities
6. 高风险输出必须转为 proposal
7. 必须保留 trace
```

---

#### 11.5.8 ProjectInitGraph

适用：

- 初始化新小说项目；
- 创建规划骨架；
- 引导用户补全核心设定。

流程：

```text
Project Brief
→ Template Selector
→ Folder / File Plan Builder
→ Risk Review
→ create_folder / create_file actions
```

第一阶段可以直接复用 Agent Chat 的文件 action，不需要后端直接写 vault。

---

#### 11.5.9 WorldbuildingGraph

适用：

- 补全世界观；
- 设计力量体系、地图、势力、规则、禁忌；
- 检查世界观规则是否自洽。

流程：

```text
Request
→ Existing World Asset Retrieval
→ Genre / Constraint Extraction
→ World Rule Planner
→ Contradiction Review
→ Markdown Update / Proposal
```

世界观硬规则属于高影响规划资产。修改已确认规则时，默认生成 proposal。

---

#### 11.5.10 SeriesOutlineGraph / VolumeOutlineGraph

适用：

- 生成系列大纲；
- 从系列大纲拆卷纲；
- 根据已写正文回收和修订卷纲。

流程：

```text
Request
→ Parent Outline Retrieval
→ Open Threads Retrieval
→ Major Turn Planner
→ Consistency Review
→ Markdown Update / Proposal
```

---

#### 11.5.11 CharacterArcGraph / PlotlineGraph

适用：

- 梳理主要人物弧光；
- 建立主线、支线、伏笔线、反派线、感情线；
- 检查某章是否推进了既定弧光或情节线。

流程：

```text
Request
→ Entity / Fact / Planning Retrieval
→ Arc or Plotline Planner
→ Timeline and Knowledge Review
→ Markdown Update / Proposal
```

---

#### 11.5.12 ChapterGoalGraph

适用：

- 将卷纲拆成章节目标；
- 为单章补充爽点、信息增量、钩子和出场人物；
- 检查章节目标是否服务卷目标。

流程：

```text
Volume Outline
→ Plotline and Arc Retrieval
→ Chapter Goal Planner
→ Dependency Review
→ chapter_goal Markdown Update
```

---

#### 11.5.13 ScenePlanningGraph / BeatPlanningGraph

适用：

- 将章节目标拆成场景列表；
- 将场景拆成 beat；
- 为正文生成提供最小可执行叙事单元。

流程：

```text
Chapter Goal
→ Scene List Planner
→ Beat Planner
→ Conflict / Emotion / Information Check
→ scene_list / scene_beat Markdown Update
```

---

#### 11.5.14 ParagraphGenerationGraph

适用：

- 根据当前 beat 写一段正文；
- 根据场景目标生成若干段；
- 在长篇规划约束下续写。

流程：

```text
Current Beat
→ Scene and Chapter Goal Retrieval
→ Character Arc / Plotline / Fact Retrieval
→ Style Reference Retrieval
→ Paragraph Writer
→ Grounding and Planning Reviewer
→ Patch Builder
```

---

#### 11.5.15 PlanReconcileGraph

适用：

- 用户直接写了正文，需要反向更新规划；
- 正文与章节目标、人物弧光或世界观出现偏离；
- 检查规划资产是否已经过时。

流程：

```text
Changed Text / Chapter
→ Claim and Event Extraction
→ Planning Asset Retrieval
→ Divergence Detection
→ Update Suggestion
→ Proposal / Markdown Patch
```

---

## 12. Reviewer 设计

### 12.1 Reviewer 不应完全 optional

对于会写入正文的流程，至少应启用轻量 reviewer。

#### 必选 reviewer

```text
Patch Safety Reviewer
- patch 是否只改允许范围
- base hash 是否匹配
- 是否破坏 Markdown
- 是否过度标注

Grounding Reviewer
- 是否违反检索到的硬事实
- 是否忽略关键证据

Planning Reviewer
- 是否偏离当前章节目标、场景目标或 beat
- 是否违背已确认人物弧光、情节线或卷纲
- 是否破坏世界观硬规则

Link Density Reviewer
- 双链密度是否超过阈值
```

#### 条件启用 reviewer

```text
Consistency Reviewer
- 高风险续写
- 用户要求吃书检查
- 引入新设定
- 涉及关键人物状态变化

Style Reviewer
- 用户明确指定风格
- 需要贴合当前章节文风
```

---

### 12.2 Reviewer 分层

```text
规则检查：
- patch 范围
- base hash
- 双链密度
- 禁止改写区域

轻模型检查：
- 是否偏离 prompt
- 是否疑似冲突
- 是否引入未声明设定

强模型检查：
- 高风险一致性检查
- 大段剧情续写
- 复杂人物关系
```

---

## 13. `[[ ]]` 自动标注策略

### 13.1 内部 mention 与外部 wikilink 分离

```text
内部 mentions：
- 用于检索、记忆、GraphRAG、吃书检查
- 可以密集记录
- 不直接污染正文

外部 wikilinks：
- 写回 Markdown
- 影响 Obsidian 图谱和正文观感
- 必须克制
```

---

### 13.2 标注流程

```mermaid
flowchart TD
    A[Writer 生成干净正文] --> B[Entity Linker 识别候选实体]
    B --> C[Link Policy Scorer]
    C --> D[Apply Link Rules]
    D --> E[Link Density Reviewer]
    E --> F[生成带适量双链的文本]
```

---

### 13.3 默认标注规则

应该标注：

```text
1. 用户 prompt 明确提到的实体
2. 当前场景核心人物
3. 当前场景核心地点
4. 当前情节核心物品 / 功法 / 势力
5. 新登场的重要实体
6. 本章首次出现的重要实体
7. 发生状态变化的实体
8. 与检索上下文强相关的实体
9. 作者确认过的重要实体
```

不应该标注：

```text
1. 普通名词
2. 无关路人
3. 同段落重复出现的实体
4. 上一句刚标过的实体
5. 只出现一次且不重要的临时名词
6. 破坏阅读体验的位置
7. 系统低置信实体
```

---

### 13.4 标注密度

默认轻量标注：

```text
每 500～800 个中文字符最多 3～6 个 [[ ]]
同一实体在同一场景默认只标首次
新实体和状态变化可额外标注
```

三种模式：

```text
轻量标注：正文默认，只标核心实体
标准标注：核心实体 + 新实体 + 状态变化实体
密集标注：设定整理 / 资料导入，不建议正文使用
```

---

## 14. Proposal 机制

### 14.1 什么时候生成 proposal

以下情况应生成 proposal：

```text
1. AI 生成了新人物
2. AI 生成了新地点
3. AI 生成了新物品 / 功法 / 组织
4. AI 改变了人物状态
5. AI 改变了人物关系
6. AI 发现新别名
7. AI 发现潜在冲突事实
8. AI 建议新增双链标注
9. AI 修改已确认世界观硬规则
10. AI 改变系列终局、卷纲核心转折或人物长期弧光
11. 正文偏离规划，需要反向更新章节目标、情节线或人物弧光
```

---

### 14.2 proposal 示例

#### 新实体

```json
{
  "proposal_type": "new_entity",
  "payload": {
    "canonical_name": "焚天九转",
    "entity_type": "skill",
    "description": "本次续写中新出现的功法"
  },
  "confidence": 0.78,
  "risk_level": "medium",
  "status": "pending"
}
```

#### 新事实

```json
{
  "proposal_type": "new_fact",
  "payload": {
    "subject": "萧炎",
    "predicate": "has_skill",
    "object": "焚天九转",
    "valid_from": "第一卷/第10章.md#chunk_120"
  },
  "confidence": 0.72,
  "risk_level": "high",
  "status": "pending"
}
```

#### 新别名

```json
{
  "proposal_type": "new_alias",
  "payload": {
    "entity": "萧炎",
    "alias": "炎帝",
    "alias_type": "title"
  },
  "confidence": 0.91,
  "risk_level": "low",
  "status": "auto_accepted_low_risk"
}
```

---

### 14.3 proposal UI

侧边栏展示：

```text
待确认新实体：3
待确认新事实：2
潜在冲突：1
建议双链标注：5
```

用户可以：

```text
接受
拒绝
编辑后接受
合并到已有实体
标记为临时设定
```

---

## 15. Trace 与调试

### 15.1 每次请求记录

```json
{
  "request_id": "uuid",
  "mode": "continue",
  "current_file": "第一卷/第10章.md",
  "entities": ["萧炎", "骨灵冷火"],
  "retrieval": {
    "graph_hits": [],
    "fts_hits": [],
    "vector_hits": [],
    "reranked_hits": []
  },
  "planning_context": {
    "chapter_goal": null,
    "scene": null,
    "beat": null,
    "character_arcs": [],
    "plotlines": [],
    "world_rules": []
  },
  "context_pack": {},
  "agent_steps": [],
  "model_calls": [],
  "review": {},
  "patch": {},
  "proposals": [],
  "cost": {}
}
```

---

### 15.2 调试面板

Obsidian 插件可以提供“为什么这样写？”面板：

```text
本次识别实体：
- 萧炎
- 骨灵冷火

使用证据：
- 第一卷/第8章，第12段
- 设定/异火.md，第3段

使用规划：
- 第10章目标：主角第一次意识到异火异常
- 场景03 beat：发现异常 → 试探 → 留下悬念
- 人物弧光：主角从被动求生转向主动调查

生成约束：
- 萧炎已经见过骨灵冷火
- 当前章节不得暴露主角真实身份

生成风险：
- 引入了新功法“焚天九转”，待确认
```

---

## 16. 失败路径与兜底

系统必须承认失败，而不是假装成功。

### 16.1 常见失败

```text
1. 没检索到相关设定
2. 检索到互相矛盾的设定
3. 实体识别不确定
4. 用户 prompt 太模糊
5. 生成内容与事实冲突
6. patch 无法安全应用
7. 本地索引落后
8. LLM 调用失败
9. 成本超过预算
10. 缺少章节目标 / 场景 beat 等上游规划资产
11. 正文与已确认规划资产明显偏离
```

---

### 16.2 返回格式

#### 实体模糊

```json
{
  "status": "needs_confirmation",
  "reason": "ambiguous_entity",
  "candidates": [
    {
      "entity": "萧炎",
      "confidence": 0.62
    },
    {
      "entity": "炎帝",
      "confidence": 0.58
    }
  ],
  "safe_action": "continue_without_entity_binding"
}
```

#### 部分成功

```json
{
  "status": "partial_success",
  "generated_text": "...",
  "warnings": [
    "未找到‘骨灵冷火’的可靠历史记录，本次续写未强绑定该设定。"
  ]
}
```

#### patch 冲突

```json
{
  "status": "patch_conflict",
  "reason": "base_content_hash_mismatch",
  "suggestion": "请查看 diff 后手动应用。"
}
```

---

## 17. 评估体系

### 17.1 为什么 MVP 就要有评估

RAG 和 Agent 不能只靠手感判断。

没有评估集，系统后期会出现：

```text
检索看起来有结果，但经常没召回关键证据
回答看起来合理，但其实没有依据
吃书检查漏报
Agent 成本失控
改一处逻辑导致另一类任务退化
```

---

### 17.2 初始评估集

建议 MVP 建 30～50 条评估样例。

覆盖：

```text
人物首次出场
人物当前状态
人物所属势力
物品归属
能力获得
身份暴露
地点归属
事件结果
关系变化
上次出现
吃书冲突
章节目标召回
场景 beat 召回
人物弧光推进
正文偏离规划
规划资产反向更新
```

评估样例格式：

```json
{
  "query": "萧炎之前是否见过骨灵冷火？",
  "mode": "qa",
  "current_position": {
    "chapter_no": 10
  },
  "expected_entities": ["萧炎", "骨灵冷火"],
  "expected_evidence_chunks": [812],
  "expected_answer_keywords": ["已经见过", "第8章"],
  "forbidden_claims": ["第一次见到"]
}
```

---

### 17.3 指标

```text
Entity Linking Accuracy
Retrieval Recall@5
Retrieval Recall@10
Planning Context Recall@5
Evidence Precision
Answer Groundedness
Conflict Detection Precision
Conflict Detection Recall
Planning Alignment Score
Patch Safety Pass Rate
Average Cost per Request
Average Latency
```

---

### 17.4 回归测试

每次改检索、chunk、rerank、prompt、Agent plan，都应跑一遍评估集。

目标不是一开始分数很高，而是保证系统不会越改越坏。

---

## 18. 安全与权限

### 18.1 本地优先

默认所有索引、图谱、向量库、trace 都在本地。

```text
Obsidian vault 原文：本地
SQLite：本地
ChromaDB / FAISS：本地
Trace：本地
```

模型调用可能走云端 API，但应让用户知道发送了什么内容。

---

### 18.2 最小上下文上传

请求模型时不应上传整个 vault，只上传 context packing 后的必要片段。

上下文中应包含：

```text
当前上下文
必要 facts
必要证据
风格片段
用户指令
```

不应包含：

```text
无关章节全文
整个设定库
用户未授权的敏感文件
```

---

### 18.3 写入权限

所有写入分级：

```text
低风险：
- 插入生成文本
- 添加少量双链
- 新建草稿状态的规划资产

中风险：
- 新增实体 proposal
- 新增事实 proposal
- 修改草稿状态的章节目标、场景列表或 beat

高风险：
- 修改正式 facts
- 修改已确认世界观硬规则、系列终局、卷纲核心转折或人物长期弧光
- 合并实体
- 批量重建索引
- 删除实体 / 文件
```

高风险必须用户确认。

---

## 19. MVP 开发路线

### Phase 1：Obsidian 插件与 FastAPI 通信

目标：

```text
插件读取当前文件、选区、光标
发送到本地 FastAPI
后端返回 mock 文本
前端插入编辑器
```

交付：

```text
Obsidian Plugin 基础壳
FastAPI /health
/generate mock
editor insert / replace
```

---

### Phase 2：项目初始化与规划骨架

目标：

```text
初始化小说设定骨架
创建 Markdown 规划资产骨架
提供世界观、系列大纲、卷纲、人物弧光、章节目标模板
插件端直接创建缺失的固定目录和 Markdown 模板
```

交付：

```text
NovelForge: Initialize Novel Settings
/project/init/plan 或 /agent/chat 初始化 prompt
默认设定目录与模板文件
作品设定主页
规划资产补全提示
```

---

### Phase 3：SQLite 基础索引

目标：

```text
dirty files
file hash
chunk hash
files / chunks 表
wikilink 解析
entities / mentions 基础索引
planning_assets 基础索引
```

交付：

```text
/sync/plan
/sync/apply
SQLite 初始化
双链实体索引
planning asset frontmatter 解析
```

MVP 实施取舍：

```text
已跑通：插件 dirty 队列 → /sync/plan → /sync/apply → SQLite 派生索引
实体来源：仅 wikilink 与实体类 nf_type 文件
planning_assets 来源：仅 Markdown frontmatter + H1/title + 摘要
暂不包含：向量索引、LLM 实体抽取、复杂实体消歧
```

---

### Phase 4：Planning Asset 索引

目标：

```text
识别 world / outline / arc / plotline / chapter_goal / scene_list / scene_beat
建立 planning_edges
把章节目标、场景、beat 与正文 chunk 关联
支持规划资产调试检索
```

交付：

```text
/retrieve/planning-context
planning_assets / planning_edges
规划资产 debug panel
正文与章节目标 / beat 的基础关联
```

MVP 实施取舍：

```text
已跑通：/sync/apply 后重建 planning_edges
自然实体边：规划文件正文中的 [[双链]] → planning_asset involves_entity entity
显式边：frontmatter parents / related_plotlines（可选 override）
保守推断边：series_outline → volume_outline → chapter_goal → scene_list → scene_beat → draft_chunk
已跑通：/retrieve/planning-context 按 current_file / asset_id / 卷章场景编号返回上游规划上下文
路径 / 标题兜底：可从 第01卷 / 第001章 / 场景01 等常见命名推断编号
暂不包含：复杂 UI debug panel、LLM 推断边、正文完全无 nf_type 时的自动章节定位、要求用户维护 related_entities
```

---

### Phase 5：FTS5 关键词检索

目标：

```text
chunks_fts
BM25 查询
按实体名 / 别名 / 原文关键词 / 规划资产标题召回
```

交付：

```text
/search_fts
FTS 同步
检索调试接口
```

当前状态：已跑通。`/sync/apply` 会维护 `chunks_fts`，`/search_fts` 返回 BM25 score、chunk 路径、行号、snippet 和 matched entities；暂未接入 Hybrid RAG、rerank 或 Agent Chat 上下文。

---

### Phase 6：ChromaDB / FAISS 向量索引

目标：

```text
chunk embedding
metadata 绑定 chunk_id
按语义召回
按 entity_ids / chapter_no 过滤
按 planning_asset_id / asset_type 过滤
```

交付：

```text
/search_vector
chunk upsert / delete
向量索引同步
```

当前状态：已跑通。`/sync/apply` 可配置地把有效 chunks 写入本地 ChromaDB，record id 使用 `chunk:{chunk_id}`，metadata 绑定 SQLite chunk/file/planning/entity 信息；`/search_vector` 支持语义召回和基础 metadata 过滤，并已作为 Hybrid RAG 的一路召回接入 `/retrieve/context` 和 Agent Chat 上下文。

---

### Phase 7：Hybrid RAG

目标：

```text
Entity Linking
Graph Retrieval
Planning Asset Retrieval
FTS Retrieval
Vector Retrieval
Merge
Rerank
Context Packing
```

交付：

```text
/retrieve/context
可解释 rerank reasons
RAG debug panel
```

当前状态：已跑通。`/retrieve/context` 会组合保守 Entity Linking、实体 mention 图谱召回、Planning Asset Retrieval、FTS5/BM25 和 ChromaDB 向量召回，按来源、实体命中、规划资产类型、章节距离和未来章节惩罚做可解释 rerank，再输出 `packed_context`、sections、hits、planning assets 和 warnings。`/agent/chat` 每轮自动注入 packed context，Obsidian Chat 会在 assistant 回复中显示折叠式 RAG debug panel。无 embedding key 或向量检索失败时降级为 Planning Asset + FTS + graph，不中断 Agent Chat。

---

### 阶段重排说明

原 Phase 8 / 9 / 10 同时覆盖了规划生成 workflow、章节 / 场景 / beat 到正文的闭环，以及 ContinueWritingGraph 本身，粒度存在重叠。落地顺序应先交付用户可见、可审计的正文续写垂直切片，再扩展章节 / 场景 / beat 生成闭环，最后实现完整规划类 Agent Workflow。

因此后续阶段按以下职责拆分：

```text
Phase 8：ContinueWritingGraph 垂直切片，让 /generate continue 可用且 trace 可审计
Phase 9：章节目标 / 场景 / beat 到正文生成闭环增强
Phase 10：完整规划类 Agent Workflow，包括 /planning/expand 和 /planning/reconcile
Phase 11：完整 Proposal 机制
```

---

### Phase 8：ContinueWritingGraph 垂直切片

目标：

```text
/generate continue
Request Planner
Planning / RAG Context Retrieval
Writer
Planning Reviewer
Patch Builder
trace 记录
```

交付：

```text
/generate 续写路径正式接入 ContinueWritingGraph
读取 Hybrid RAG packed context 和上游 planning assets
Planning Reviewer 输出 pass / warning / fail
patch 插入 Obsidian
trace 记录请求、检索证据、writer prompt、reviewer 结果和 patch
```

实施取舍：

```text
这是 Phase 9 / Phase 10 的最小可用闭环。
本阶段不实现完整 proposal、Auto Linker、完整 Consistency Reviewer。
缺少章节目标、场景或 beat 时不阻断写作，只在 warnings 和 trace 中记录规划约束缺口。
```

当前状态：已跑通，并已作为第一条 LangGraph 接入链路。`/generate` 在 `mode == "continue"` 时进入 LangGraph `StateGraph` 版 ContinueWritingGraph；`/rewrite` 已迁移到 LangGraph `RewriteGraph`，保持原 patch 行为。续写 graph 固定执行 Request Planner、Retrieve Context、Planning Constraints、Writer、Patch Builder、Planning Reviewer、Response Builder、Trace Payload。Writer prompt 已注入 Hybrid RAG 的 `packed_context`、planning assets、top hits、当前文件、光标附近正文和用户 prompt，并移除了“当前版本没有完整 RAG”的旧描述。

Planning Reviewer 先运行确定性检查，包括空输出、Markdown 代码块泄漏、解释性前后缀、双链密度、缺失 chapter_goal / scene_beat 规划资产、patch 目标和插入位置异常；随后使用同一个 generation model 做轻量 JSON reviewer，返回 `pass | warning | fail`、summary、warnings 和 evidence refs。`pass` 与 `warning` 返回可自动应用的 insert patch，warning 会透出到 response；`fail` 或 reviewer JSON 不可解析时返回 `partial_success`，保留 patch 预览但设置 `patch.auto_apply=false`。

Trace 已记录 LangGraph runner、原始 request、request planner 输出、retrieval request/response、writer prompt/result、deterministic reviewer findings、reviewer prompt/result、planning review、patch、final response，并在 token usage 中区分 writer / reviewer usage。

---

### Phase 9：章节目标 / 场景 / beat 到正文生成闭环

目标：

```text
章节目标拆场景
场景拆 beat
beat 生成段落
正文偏离规划 warning / proposal 入口
```

交付：

```text
ParagraphGenerationGraph
依赖 Phase 8 的 ContinueWritingGraph 生成段落
Planning Reviewer 检查段落是否偏离 chapter_goal / scene / beat
trace 记录上游规划证据
正文反向更新规划 proposal 的最小入口
```

当前状态：已完成续写闭环增强切片。`/generate mode=continue` 使用 LangGraph `StateGraph` 版 ContinueWritingGraph。Graph 在 Retrieve Context 后新增 Planning Constraints 阶段，从 Hybrid RAG 的 planning assets 和 top hits 中提取 chapter_goal、scene_list / scene、scene_beat 等结构化约束，并单独注入 Writer 与 Planning Reviewer prompt。Trace 已记录 `planning_constraints`。Planning Reviewer JSON 支持 `planning_deviation` proposal suggestion；步骤 11 后该 suggestion 会持久化为 pending proposal。后端不会直接写 vault。

---

### Phase 10：规划类 Agent Workflow

目标：

```text
ProjectInitGraph
WorldbuildingGraph
SeriesOutlineGraph
VolumeOutlineGraph
CharacterArcGraph
PlotlineGraph
ChapterGoalGraph
ScenePlanningGraph
BeatPlanningGraph
PlanReconcileGraph
```

交付：

```text
/planning/expand
/planning/reconcile
规划资产 Markdown patch
规划偏离 warning / proposal
```

当前状态：已完成最小闭环，并已迁移到 LangGraph `PlanningWorkflowGraph`。后端 LLM 驱动的 `/planning/expand` 与 `/planning/reconcile` 复用 Hybrid RAG 检索当前规划上下文，返回待授权 `AgentFileAction` 和 `ProposalSuggestion`，不直接写 vault。`/planning/expand` 当前覆盖 `chapter_to_scene_list` 与 `scene_list_to_beats`；`/planning/reconcile` 当前覆盖 draft 与 chapter_goal / scene_list / scene_beat 的反向对比。Obsidian Agent Chat 现在统一调用 `/agent/chat`，由 LangGraph `SystemGraph` 规则优先识别 `/expand scenes`、`/expand beats`、`/reconcile`、`/check` 等 slash 文本或自然语言请求，再路由到 planning expand / reconcile、continue current file、普通 Agent Chat、consistency check 或多章节写作委托，并复用现有工具卡片授权流程。`/agent/route` 已迁移到 LangGraph `AgentRouterGraph`，但只作为兼容和调试接口保留。完整 Project / World / Series / Volume / Arc / Plotline 独立规划子图仍留到后续阶段。

---

### Phase 11：Proposal 机制

目标：

```text
新实体 proposal
新别名 proposal
新事实 proposal
规划资产变更 proposal
用户确认 UI
```

交付：

```text
/proposals/list
/proposals/accept
/proposals/reject
Obsidian proposal side panel
```

当前状态：已完成最小闭环。后端新增 SQLite `proposals` 表和 `/proposals/list`、`/proposals/accept`、`/proposals/reject`。`/generate continue`、`/planning/reconcile`、`/agent/chat` 的合法 `proposal_suggestions` 会持久化为 pending proposal，并在 response / trace 中回填 `proposal_id` / `persisted_proposals`。当前支持 `planning_deviation`、`planning_asset_update`、`new_entity`、`new_alias`、`new_fact`、`new_relation`。接受 proposal 只更新 proposal 状态，不直接写 vault；可执行 Markdown 变更仍通过 `accept_actions` 交给 Obsidian 插件授权执行。插件端已新增最小 `NovelForge Proposals` 面板，用于刷新 pending proposals、授权执行 accept actions、接受或拒绝。编辑后接受、合并到已有实体和复杂冲突合并 UI 留给后续增强。

---

### Phase 12：吃书检查

目标：

```text
facts 增强
claim extraction
conflict detection
structured report
```

交付：

```text
/check-consistency
冲突 UI
证据展示
```

---

### Phase 13：评估与回归

目标：

```text
建立 30～50 条评估样例
跑 RAG 召回测试
跑规划资产召回测试
跑 QA groundedness
跑冲突检测
跑章节目标 / beat 到正文生成一致性测试
```

交付：

```text
/eval/run
eval report
回归测试脚本
```

---

## 20. 推荐技术栈

### 前端

```text
TypeScript
Obsidian Plugin API
Obsidian DOM API
Claudian-style chat / write-edit interaction
fetch / EventSource / Streaming fetch
CodeMirror editor API
```

### 后端

```text
Python 3.11+
FastAPI
Uvicorn
Pydantic
SQLite
SQLite FTS5
ChromaDB 或 FAISS
LangGraph
LiteLLM / OpenAI SDK / 其他模型 SDK
```

### 数据层

```text
SQLite：权威结构层
planning_assets / planning_edges：长篇规划索引层
SQLite FTS5：关键词检索层
ChromaDB / FAISS：语义检索层
文件系统：Obsidian vault 原文
JSON trace：调试与回放
```

---

## 21. 风险与取舍

### 21.1 Entity Linking 不稳定

风险：

```text
实体识别错误会导致 GraphRAG 全链路偏移。
```

缓解：

```text
双链和文件名优先
alias 表
低置信候选
用户确认
trace 可调试
```

---

### 21.2 共现关系污染图谱

风险：

```text
主角、核心势力变成超级节点，什么都能召回。
```

缓解：

```text
边权重
高度节点惩罚
默认一跳
二跳受限
source_type 分级
```

---

### 21.3 facts 过度结构化导致成本高

风险：

```text
过早抽取大量 facts，会增加复杂度和错误率。
```

缓解：

```text
MVP 只抽高价值事实
AI 抽取进入 proposal
用户确认重要事实
事实类型逐步扩展
```

---

### 21.4 Agent 成本失控

风险：

```text
多轮检索、多轮模型调用导致一次请求很贵。
```

缓解：

```text
max_steps
max_model_calls
max_retrieval_calls
预算授权
trace
高成本前确认
```

---

### 21.5 过度标注污染正文

风险：

```text
Markdown 可读性下降，作者反感。
```

缓解：

```text
默认轻量标注
密度阈值
Link Density Reviewer
一键移除 AI 标注
内部 mention 与外部 wikilink 分离
```

---

### 21.6 patch 写坏正文

风险：

```text
用户编辑过程中 AI patch 基于旧版本应用，造成覆盖。
```

缓解：

```text
base_content_hash
diff 预览
冲突检测
用户确认
只允许 patch，不允许后端直接写文件
```

---

### 21.7 规划资产过度约束创作

风险：

```text
如果系统把世界观、大纲、章节目标当成硬闸门，作者会觉得写作被流程绑死。
网文创作经常需要临场加角色、改节奏、换冲突、提前回收伏笔。
```

缓解：

```text
规划链路默认是软约束
允许跳层写作和直接写正文
偏离规划时先 warning / proposal
只在用户开启严格模式时阻断高风险生成
```

---

### 21.8 Markdown 与结构化索引不一致

风险：

```text
作者直接移动、改名或编辑规划文件后，planning_assets / planning_edges 可能过期。
```

缓解：

```text
Markdown 永远是主事实源
SQLite / FTS / Vector / Graph 都是派生索引
通过 file_hash / chunk_hash / content_hash 触发增量重建
冲突时以 Markdown 为准，并生成 sync warning
```

---

## 22. 最终推荐形态

最终系统应形成以下闭环：

```text
Obsidian：
- 写作界面
- Markdown 文件系统
- 项目初始化骨架
- 世界观 / 大纲 / 人物弧光 / 情节线 / 章节目标 / 场景 / beat 规划文件
- 原生双链
- Metadata cache
- 插件 UI
- patch 应用与用户确认

Python Server：
- 同步与 hash diff
- Planning Asset Parser
- SQLite 结构库
- FTS5 关键词检索
- ChromaDB / FAISS 向量库
- Hybrid GraphRAG
- LangGraph Workflow
- Agent 预算与 trace
- proposal 管理
- 生成与审校

RAG：
- Entity Linking
- Graph Retrieval
- Planning Asset Retrieval
- Keyword Retrieval
- Vector Retrieval
- Rerank
- Context Packing
- Evidence Trace

Agent：
- Request Planner
- Workflow Selector
- ProjectInitGraph
- World / Outline / Arc / Plotline / Chapter / Scene / Beat 规划子图
- ParagraphGenerationGraph
- PlanReconcileGraph
- Tool Permission
- Budget Control
- Reviewer
- Patch Builder
- Proposal Extractor

事实系统：
- facts 带时间线
- facts 带证据
- facts 带知情状态
- AI 新事实先 proposal
- 高价值事实优先结构化

规划系统：
- Markdown 是主事实源
- planning_assets / planning_edges 是派生索引
- 世界观到段落生成形成软约束链
- 正文偏离规划时生成 warning / proposal
- 段落生成优先读取当前 beat、章节目标、人物弧光和情节线

双链标注：
- 内部识别密集
- 正文写回克制
- 默认轻量标注
- 密度可控
- 可回滚
```

---

## 23. 简化版落地优先级

如果资源有限，建议优先做这 8 件事：

```text
1. Obsidian 插件 + FastAPI + patch 插入跑通
2. 项目初始化骨架 + Markdown 规划模板跑通
3. SQLite files / chunks / entities / mentions / planning_assets 跑通
4. planning_edges + /retrieve/planning-context 跑通
5. SQLite FTS5 关键词检索跑通
6. ChromaDB 向量检索跑通
7. Hybrid RAG + Planning Asset Retrieval + rerank + context packing 跑通
8. ContinueWritingGraph + Planning Reviewer + trace 跑通
```

然后再做：

```text
9. 章节目标 / 场景 / beat 到正文生成闭环增强
10. 规划类 Agent Workflow：/planning/expand + /planning/reconcile
11. proposal 机制
12. facts 时间线
13. 吃书检查
14. eval 回归测试
15. FreeAgentGraph
```

不要一开始就做完全自由 Agent。  
不要一开始就做复杂 LLM 关系抽取。  
不要一开始就追求自动维护所有设定。  
不要让模型直接裸写百万字。  
先让系统在“规划资产可维护、章节目标可追踪、beat 能约束正文、检索可解释、patch 安全、成本可控”这几件事上稳定下来。

---

## 24. 最终一句话总结

> 长篇规划增强版方案的核心不是让 AI 直接写完百万字，而是让系统长期管理小说蓝图、事实、人物状态和叙事意图，再让 AI 的每一步生成都被规划资产和检索证据约束、被 Workflow 管控、被 Reviewer 检查、被 patch 安全写入、被 proposal 机制隔离风险、被 trace 和 eval 持续改进。这样它才适合服务一个会写几十万到几百万字的长期网文项目。

---

## 25. 多 Agent 重构决策记录 / ADR

> 日期：2026-05-16
> 状态：Phase 0 / Phase 1 已启动
> 背景：现有系统已具备 `AgentOrchestratorGraph`、规划 workflow、续写 workflow、Hybrid RAG、proposal 和 trace，但长期扩展到写作、规划、审核、RAG、KG 构建和可解释 UI 时，单一 Orchestrator 会继续膨胀。因此采用分阶段迁移，不一次性推倒重来。

### 25.1 已确认原则

- `/agent/chat` 最终由 `SystemGraph` 作为唯一顶层入口；Phase 1 已切换入口，现有子图继续复用。
- 顶层路由规则优先：slash、多章节、下一章、跳章、缺少当前文件、检查等明确场景先由规则处理；LLM planner 只处理自然语言歧义和参数抽取。
- Markdown 是唯一 canonical source；SQLite、FTS、Chroma、Graph 和 KG 都是带证据的结构化记忆或派生索引。
- Obsidian `[[ ]]` 继续作为确定性输入，只自动进入 entity / mention / link / planning graph，不直接确认 facts / relations / events。
- 章节 frontmatter `summary` 只作为后续写作上下文；agent 创建新章节时默认生成 summary，不追踪摘要是作者写还是 agent 写。
- 设定、规划、摘要、KG、原文 chunk 和向量/关键词召回统一通过 Context Policy 进入 EvidencePack，不全量塞入 prompt。
- EvidencePack 后续升级为跨子图强 schema，区分 `hard / soft / hint` evidence。
- Reviewer 分层：写作内审只做轻量必要闸门；独立 `/check` 负责深度一致性、timeline、角色知情状态、规划兑现和 proposal 建议。
- 正文可以合理偏离规划，但必须通过 warning / proposal / reconcile 让规划层感知变化。
- confirmed KG 第一版采用 `entities / aliases / facts / relations / events + typed facts`，不急着拆复杂本体专表。
- agent 写作/审核后的 KG extraction 只生成 pending proposal；用户接受后才写 confirmed KG；第一版不自动接受。
- KG 可视化第一版以实体详情/证据面板为主，局部图谱视图后置。

### 25.2 分阶段迁移路线

```text
Phase 0：文档基线
Phase 1：SystemGraph 接管 /agent/chat，规则优先 router + risk_gate，复用现有子图
Phase 2：ContextPolicy + 强 schema EvidencePack，检索 fan-out/fan-in
Phase 3：统一 WritingGraph，单章续写和多章节写作共用流程
Phase 4：Reviewer 分层与 risk_gate 联动
Phase 5：KG v1，confirmed structured memory + proposal 驱动写入
Phase 6：可解释 UI 与 KG 实体详情/证据面板
```

### 25.3 Phase 1 当前落地

- `/agent/chat` 已进入 `SystemGraph`，响应 schema 保持 `AgentChatResponse` 兼容。
- `SystemGraph` 执行 `intake → planner? → risk_gate → retrieve → route → 子图 → response_builder → save_trace`。
- 明确 slash、多章节、下一章、跳章和缺少当前文件等场景由规则优先处理；低置信 planner 结果降级到普通 Agent Chat。
- `risk_gate` 在 trace 中记录 `risk_level`、`write_mode` 和 `required_reviewers`。
- `planning_expand`、`planning_reconcile`、`continue_current_file`、`general_agent_chat`、`rewrite`、`consistency_check` 均由 `SystemGraph` 直接路由到现有子图。
- `multi_chapter_write` 过渡期委托现有 `AgentOrchestratorGraph`，保留多章节 writer、并行 reviewer、Coordinator、PatchSafety 和 summary 写入能力；顶层 trace 合并委托 trace 的 `agent_loop` / `multi_agent` 关键字段。

### 25.4 Phase 2 当前落地

- 已新增统一 `ContextPolicy`，`/agent/chat`、普通 Agent Chat、续写、规划 expand/reconcile、一致性检查和多章节写作都通过它取得上下文。
- ContextPolicy 第一版仍复用 `HybridRetriever`，但接口已按 planning、summary、KG signals、keyword/vector fan-out/fan-in 的方向建模；后续可以拆并行 retriever 而不改 workflow 调用方。
- EvidencePack 已升级为强 schema，包含 `task_type`、`target_scope`、`sections`、扁平 `items`、`gaps` 和 `budget_report`。
- Evidence item 明确区分 `hard / soft / hint`：Markdown 原文、当前文件/选区和规划资产是 hard；章节 frontmatter summary 是 soft；现有 entity / mention / wikilink / planning_edges 图谱信号是 hint。
- Prompt 迁移为消费 EvidencePack 分区文本，同时保留 `retrieval_context` / `packed_context` 响应兼容；完整 EvidencePack 只进入 trace，不扩展主响应 schema。
- 新增 `chapter_summaries` 派生索引表，普通章节 frontmatter `summary` 不伪装成正文 chunk，也不塞入 `planning_assets`；旧库通过 schema v5 懒创建，新摘要在下一次 sync/apply 后进入索引。
- KG 在 Phase 2 只作为确定性图谱信号进入 EvidencePack，不新增 confirmed facts / relations / events，也不改变 proposal accept 流程。
