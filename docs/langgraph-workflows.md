# LangGraph Workflows

> 本文件由 `server/scripts/generate_langgraph_mermaid.py` 生成。
> 所有 Mermaid 内容来自当前后端 LangGraph compiled graph 的 `get_graph().draw_mermaid()`。

## System Overview

顶层 SystemGraph 通过 wrapper node 调用各受控子图。`intake` 先做规则优先识别；歧义请求进入 `planner`；`risk_gate` 补充风险和 reviewer 要求；`route` 根据 `task_plan.primary_task` 分发到对应子图。

```mermaid
---
config:
  flowchart:
    curve: linear
---
graph TD;
	__start__([<p>__start__</p>]):::first
	intake(intake)
	planner(planner)
	risk_gate(risk_gate)
	retrieve(retrieve)
	route(route)
	response_builder(response_builder)
	save_trace(save_trace)
	error_response(error_response)
	ContinueWritingGraph(ContinueWritingGraph)
	PlanningWorkflowGraph(PlanningWorkflowGraph)
	AgentChatGraph(AgentChatGraph)
	AgentOrchestratorGraph(AgentOrchestratorGraph)
	RewriteGraph(RewriteGraph)
	ConsistencyCheckGraph(ConsistencyCheckGraph)
	__end__([<p>__end__</p>]):::last
	AgentChatGraph -.-> error_response;
	AgentChatGraph -.-> response_builder;
	AgentOrchestratorGraph -.-> error_response;
	AgentOrchestratorGraph -.-> response_builder;
	ConsistencyCheckGraph -.-> error_response;
	ConsistencyCheckGraph -.-> response_builder;
	ContinueWritingGraph -.-> error_response;
	ContinueWritingGraph -.-> response_builder;
	PlanningWorkflowGraph -.-> error_response;
	PlanningWorkflowGraph -.-> response_builder;
	RewriteGraph -.-> error_response;
	RewriteGraph -.-> response_builder;
	__start__ --> intake;
	intake -.-> error_response;
	intake -.-> planner;
	intake -.-> risk_gate;
	planner -.-> error_response;
	planner -.-> risk_gate;
	response_builder -.-> error_response;
	response_builder -.-> save_trace;
	retrieve -.-> error_response;
	retrieve -.-> route;
	risk_gate -.-> error_response;
	risk_gate -.-> retrieve;
	route -.-> AgentChatGraph;
	route -.-> AgentOrchestratorGraph;
	route -.-> ConsistencyCheckGraph;
	route -.-> ContinueWritingGraph;
	route -.-> PlanningWorkflowGraph;
	route -.-> RewriteGraph;
	route -.-> error_response;
	route -.-> response_builder;
	error_response --> __end__;
	save_trace --> __end__;
	classDef default fill:#f2f0ff,line-height:1.2
	classDef first fill-opacity:0
	classDef last fill:#bfb6fc
```

## Subgraph List

- **ContinueWritingGraph**：续写正文 — entity_linking → chapter_intent → context_composer → constraints → rule_stack → writer → enhanced_reviewer/AI 腔质量闸 → [retry?] → auto_linker → patch_safety。
- **PlanningWorkflowGraph**：规划扩展 / 对齐 — 按 workflow+mode 分支到 c2s / s2b / reconcile，含 planning_reviewer + revision loop。
- **AgentChatGraph**：自由对话 Agent — RAG → prompt → LLM → action 解析。
- **RewriteGraph**：选区改写 — prompt → LLM → patch_builder → response。
- **ConsistencyCheckGraph**：事实一致性检查 — retrieve → LLM 冲突检测 → conflict report + proposals。
- **AgentOrchestratorGraph**：Orchestrator 入口 — intake → planner → retrieve → agent loop controller → tool executor → observe → should_continue；multi_chapter_write 内部使用 EvidencePack + Writer + 并行 reviewer + Coordinator + PatchSafety。
- **AgentRouterGraph**：兼容调试用轻量路由。

## ContinueWritingGraph

续写正文 — entity_linking → chapter_intent → context_composer → constraints → rule_stack → writer → enhanced_reviewer/AI 腔质量闸 → [retry?] → auto_linker → patch_safety。

```mermaid
---
config:
  flowchart:
    curve: linear
---
graph TD;
	__start__([<p>__start__</p>]):::first
	request_planner(request_planner)
	retrieve_context(retrieve_context)
	entity_linking(entity_linking)
	chapter_intent(chapter_intent)
	context_composer(context_composer)
	planning_constraints(planning_constraints)
	rule_stack_builder(rule_stack_builder)
	writer(writer)
	patch_builder(patch_builder)
	enhanced_reviewer(enhanced_reviewer)
	auto_linker(auto_linker)
	patch_safety(patch_safety)
	response_builder(response_builder)
	save_trace(save_trace)
	error_response(error_response)
	__end__([<p>__end__</p>]):::last
	__start__ --> request_planner;
	auto_linker --> patch_safety;
	chapter_intent -.-> context_composer;
	chapter_intent -.-> error_response;
	context_composer -.-> error_response;
	context_composer -.-> planning_constraints;
	enhanced_reviewer -.-> auto_linker;
	enhanced_reviewer -.-> error_response;
	enhanced_reviewer -.-> writer;
	entity_linking --> chapter_intent;
	patch_builder -.-> enhanced_reviewer;
	patch_builder -.-> error_response;
	patch_safety -.-> error_response;
	patch_safety -.-> response_builder;
	planning_constraints -.-> error_response;
	planning_constraints -.-> rule_stack_builder;
	request_planner --> retrieve_context;
	response_builder -.-> error_response;
	response_builder -.-> save_trace;
	retrieve_context -.-> entity_linking;
	retrieve_context -.-> error_response;
	rule_stack_builder -.-> error_response;
	rule_stack_builder -.-> writer;
	writer -.-> error_response;
	writer -.-> patch_builder;
	error_response --> __end__;
	save_trace --> __end__;
	classDef default fill:#f2f0ff,line-height:1.2
	classDef first fill-opacity:0
	classDef last fill:#bfb6fc
```

## PlanningWorkflowGraph

规划扩展 / 对齐 — 按 workflow+mode 分支到 c2s / s2b / reconcile，含 planning_reviewer + revision loop。

```mermaid
---
config:
  flowchart:
    curve: linear
---
graph TD;
	__start__([<p>__start__</p>]):::first
	request_planner(request_planner)
	retrieve_expand(retrieve_expand)
	retrieve_reconcile(retrieve_reconcile)
	prompt_expand_c2s(prompt_expand_c2s)
	prompt_expand_s2b(prompt_expand_s2b)
	prompt_reconcile(prompt_reconcile)
	provider(provider)
	response_parser(response_parser)
	planning_reviewer(planning_reviewer)
	save_trace(save_trace)
	error_response(error_response)
	__end__([<p>__end__</p>]):::last
	__start__ --> request_planner;
	planning_reviewer -.-> error_response;
	planning_reviewer -.-> prompt_expand_c2s;
	planning_reviewer -.-> prompt_expand_s2b;
	planning_reviewer -.-> prompt_reconcile;
	planning_reviewer -.-> save_trace;
	prompt_expand_c2s -.-> error_response;
	prompt_expand_c2s -.-> provider;
	prompt_expand_s2b -.-> error_response;
	prompt_expand_s2b -.-> provider;
	prompt_reconcile -.-> error_response;
	prompt_reconcile -.-> provider;
	provider -.-> error_response;
	provider -.-> response_parser;
	request_planner -.-> error_response;
	request_planner -.-> retrieve_expand;
	request_planner -.-> retrieve_reconcile;
	response_parser -.-> error_response;
	response_parser -.-> planning_reviewer;
	retrieve_expand -.-> error_response;
	retrieve_expand -.-> prompt_expand_c2s;
	retrieve_expand -.-> prompt_expand_s2b;
	retrieve_reconcile -.-> error_response;
	retrieve_reconcile -.-> prompt_reconcile;
	error_response --> __end__;
	save_trace --> __end__;
	classDef default fill:#f2f0ff,line-height:1.2
	classDef first fill-opacity:0
	classDef last fill:#bfb6fc
```

## AgentChatGraph

自由对话 Agent — RAG → prompt → LLM → action 解析。

```mermaid
---
config:
  flowchart:
    curve: linear
---
graph TD;
	__start__([<p>__start__</p>]):::first
	request_planner(request_planner)
	retrieve_context(retrieve_context)
	prompt_builder(prompt_builder)
	provider(provider)
	response_parser(response_parser)
	save_trace(save_trace)
	error_response(error_response)
	__end__([<p>__end__</p>]):::last
	__start__ --> request_planner;
	prompt_builder -.-> error_response;
	prompt_builder -.-> provider;
	provider -.-> error_response;
	provider -.-> response_parser;
	request_planner -.-> error_response;
	request_planner -.-> retrieve_context;
	response_parser -.-> error_response;
	response_parser -.-> save_trace;
	retrieve_context -.-> error_response;
	retrieve_context -.-> prompt_builder;
	error_response --> __end__;
	save_trace --> __end__;
	classDef default fill:#f2f0ff,line-height:1.2
	classDef first fill-opacity:0
	classDef last fill:#bfb6fc
```

## RewriteGraph

选区改写 — prompt → LLM → patch_builder → response。

```mermaid
---
config:
  flowchart:
    curve: linear
---
graph TD;
	__start__([<p>__start__</p>]):::first
	prompt_builder(prompt_builder)
	provider(provider)
	patch_builder(patch_builder)
	response_builder(response_builder)
	save_trace(save_trace)
	error_response(error_response)
	__end__([<p>__end__</p>]):::last
	__start__ --> prompt_builder;
	patch_builder -.-> error_response;
	patch_builder -.-> response_builder;
	prompt_builder -.-> error_response;
	prompt_builder -.-> provider;
	provider -.-> error_response;
	provider -.-> patch_builder;
	response_builder -.-> error_response;
	response_builder -.-> save_trace;
	error_response --> __end__;
	save_trace --> __end__;
	classDef default fill:#f2f0ff,line-height:1.2
	classDef first fill-opacity:0
	classDef last fill:#bfb6fc
```

## ConsistencyCheckGraph

事实一致性检查 — retrieve → LLM 冲突检测 → conflict report + proposals。

```mermaid
---
config:
  flowchart:
    curve: linear
---
graph TD;
	__start__([<p>__start__</p>]):::first
	retrieve_context(retrieve_context)
	prompt_builder(prompt_builder)
	provider(provider)
	response_parser(response_parser)
	save_trace(save_trace)
	error_response(error_response)
	__end__([<p>__end__</p>]):::last
	__start__ --> retrieve_context;
	prompt_builder -.-> error_response;
	prompt_builder -.-> provider;
	provider -.-> error_response;
	provider -.-> response_parser;
	response_parser -.-> error_response;
	response_parser -.-> save_trace;
	retrieve_context -.-> error_response;
	retrieve_context -.-> prompt_builder;
	error_response --> __end__;
	save_trace --> __end__;
	classDef default fill:#f2f0ff,line-height:1.2
	classDef first fill-opacity:0
	classDef last fill:#bfb6fc
```

## AgentOrchestratorGraph

Orchestrator 入口 — intake → planner → retrieve → agent loop controller → tool executor → observe → should_continue；multi_chapter_write 内部使用 EvidencePack + Writer + 并行 reviewer + Coordinator + PatchSafety。

```mermaid
---
config:
  flowchart:
    curve: linear
---
graph TD;
	__start__([<p>__start__</p>]):::first
	request_intake(request_intake)
	planner(planner)
	retrieve_context(retrieve_context)
	agent_loop_controller(agent_loop_controller)
	tool_executor(tool_executor)
	observe(observe)
	should_continue(should_continue)
	response_builder(response_builder)
	save_trace(save_trace)
	error_response(error_response)
	__end__([<p>__end__</p>]):::last
	__start__ --> request_intake;
	agent_loop_controller -.-> error_response;
	agent_loop_controller -.-> response_builder;
	agent_loop_controller -.-> tool_executor;
	observe -.-> error_response;
	observe -.-> should_continue;
	planner -.-> error_response;
	planner -.-> retrieve_context;
	request_intake -.-> error_response;
	request_intake -.-> planner;
	response_builder -.-> error_response;
	response_builder -.-> save_trace;
	retrieve_context -.-> agent_loop_controller;
	retrieve_context -.-> error_response;
	should_continue -.-> agent_loop_controller;
	should_continue -.-> error_response;
	should_continue -.-> response_builder;
	tool_executor -.-> error_response;
	tool_executor -.-> observe;
	error_response --> __end__;
	save_trace --> __end__;
	classDef default fill:#f2f0ff,line-height:1.2
	classDef first fill-opacity:0
	classDef last fill:#bfb6fc
```

## AgentRouterGraph

兼容调试用轻量路由。

```mermaid
---
config:
  flowchart:
    curve: linear
---
graph TD;
	__start__([<p>__start__</p>]):::first
	prompt_builder(prompt_builder)
	provider(provider)
	response_parser(response_parser)
	save_trace(save_trace)
	error_response(error_response)
	__end__([<p>__end__</p>]):::last
	__start__ --> prompt_builder;
	prompt_builder -.-> error_response;
	prompt_builder -.-> provider;
	provider -.-> error_response;
	provider -.-> response_parser;
	response_parser -.-> error_response;
	response_parser -.-> save_trace;
	error_response --> __end__;
	save_trace --> __end__;
	classDef default fill:#f2f0ff,line-height:1.2
	classDef first fill-opacity:0
	classDef last fill:#bfb6fc
```
