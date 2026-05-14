# LangGraph Workflows

> 本文件由 `server/scripts/generate_langgraph_mermaid.py` 生成。
> Mermaid 内容来自当前后端 LangGraph compiled graph 的 `get_graph().draw_mermaid()`。

当前只包含代码中已经实现并可编译的 LangGraph graph；尚未实现的 Project / World / Arc / Plotline 等规划子图不会出现在这里。

## Graph 列表

- `AgentOrchestratorGraph`：`/agent/chat` 的后端总控入口，负责识别意图、选择受控子 workflow 并汇总响应。
- `ContinueWritingGraph`：`/generate mode=continue` 续写正文，包含 RAG、规划约束、Writer、Reviewer 和 patch。
- `PlanningWorkflowGraph`：`/planning/expand` 与 `/planning/reconcile` 的规划扩展 / 反向对齐 workflow。
- `AgentRouterGraph`：`/agent/route` 的兼容调试用轻量 Request Planner。
- `AgentChatGraph`：Orchestrator 调用的普通 Agent Chat 子 workflow，包含 RAG、prompt、模型调用和 action 解析。
- `RewriteGraph`：`/rewrite` 选区改写 workflow，生成单操作 patch。

## AgentOrchestratorGraph

`/agent/chat` 的后端总控入口，负责识别意图、选择受控子 workflow 并汇总响应。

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
	execute_route(execute_route)
	response_builder(response_builder)
	save_trace(save_trace)
	error_response(error_response)
	__end__([<p>__end__</p>]):::last
	__start__ --> request_intake;
	execute_route -.-> error_response;
	execute_route -.-> response_builder;
	planner -.-> error_response;
	planner -.-> retrieve_context;
	request_intake -.-> error_response;
	request_intake -.-> planner;
	response_builder -.-> error_response;
	response_builder -.-> save_trace;
	retrieve_context -.-> error_response;
	retrieve_context -.-> execute_route;
	error_response --> __end__;
	save_trace --> __end__;
	classDef default fill:#f2f0ff,line-height:1.2
	classDef first fill-opacity:0
	classDef last fill:#bfb6fc
```

## ContinueWritingGraph

`/generate mode=continue` 续写正文，包含 RAG、规划约束、Writer、Reviewer 和 patch。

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
	planning_constraints(planning_constraints)
	writer(writer)
	patch_builder(patch_builder)
	planning_reviewer(planning_reviewer)
	response_builder(response_builder)
	save_trace(save_trace)
	error_response(error_response)
	__end__([<p>__end__</p>]):::last
	__start__ --> request_planner;
	patch_builder -.-> error_response;
	patch_builder -.-> planning_reviewer;
	planning_constraints -.-> error_response;
	planning_constraints -.-> writer;
	planning_reviewer -.-> error_response;
	planning_reviewer -.-> response_builder;
	request_planner --> retrieve_context;
	response_builder -.-> error_response;
	response_builder -.-> save_trace;
	retrieve_context -.-> error_response;
	retrieve_context -.-> planning_constraints;
	writer -.-> error_response;
	writer -.-> patch_builder;
	error_response --> __end__;
	save_trace --> __end__;
	classDef default fill:#f2f0ff,line-height:1.2
	classDef first fill-opacity:0
	classDef last fill:#bfb6fc
```

## PlanningWorkflowGraph

`/planning/expand` 与 `/planning/reconcile` 的规划扩展 / 反向对齐 workflow。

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

## AgentRouterGraph

`/agent/route` 的兼容调试用轻量 Request Planner。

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

## AgentChatGraph

Orchestrator 调用的普通 Agent Chat 子 workflow，包含 RAG、prompt、模型调用和 action 解析。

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

`/rewrite` 选区改写 workflow，生成单操作 patch。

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
