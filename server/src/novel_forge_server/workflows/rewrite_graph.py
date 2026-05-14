from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from novel_forge_server.patches import build_patch
from novel_forge_server.prompts import build_messages
from novel_forge_server.schemas import GenerationRequest, GenerationResponse, TokenUsage

from .runtime import error_payload, provider_result_payload, route_on_error, workflow_trace_base
from .typing import WorkflowRuntime


class RewriteState(TypedDict, total=False):
    request: GenerationRequest
    runtime: WorkflowRuntime
    prompt: list[dict[str, str]]
    provider_result: Any
    patch: Any
    token_usage: TokenUsage
    response: GenerationResponse
    error: Exception


async def run_rewrite_graph(
    request: GenerationRequest,
    *,
    runtime: WorkflowRuntime,
) -> GenerationResponse:
    graph = build_rewrite_state_graph()
    final_state = await graph.ainvoke(
        {
            "request": request,
            "runtime": runtime,
        }
    )
    return final_state["response"]


def build_rewrite_state_graph():
    builder = StateGraph(RewriteState)
    builder.add_node("prompt_builder", prompt_builder_node)
    builder.add_node("provider", provider_node)
    builder.add_node("patch_builder", patch_builder_node)
    builder.add_node("response_builder", response_builder_node)
    builder.add_node("save_trace", save_trace_node)
    builder.add_node("error_response", error_response_node)

    builder.add_edge(START, "prompt_builder")
    builder.add_conditional_edges(
        "prompt_builder",
        lambda state: route_on_error(state, "provider"),
        {"provider": "provider", "error_response": "error_response"},
    )
    builder.add_conditional_edges(
        "provider",
        lambda state: route_on_error(state, "patch_builder"),
        {"patch_builder": "patch_builder", "error_response": "error_response"},
    )
    builder.add_conditional_edges(
        "patch_builder",
        lambda state: route_on_error(state, "response_builder"),
        {"response_builder": "response_builder", "error_response": "error_response"},
    )
    builder.add_conditional_edges(
        "response_builder",
        lambda state: route_on_error(state, "save_trace"),
        {"save_trace": "save_trace", "error_response": "error_response"},
    )
    builder.add_edge("save_trace", END)
    builder.add_edge("error_response", END)
    return builder.compile(name="RewriteGraph")


def prompt_builder_node(state: RewriteState) -> dict[str, Any]:
    try:
        return {"prompt": build_messages(state["request"])}
    except Exception as exc:
        return {"error": exc}


async def provider_node(state: RewriteState) -> dict[str, Any]:
    runtime = state["runtime"]
    try:
        provider_result = await runtime.provider.generate(
            state["prompt"],
            model=runtime.model,
            max_output_tokens=runtime.max_output_tokens,
        )
    except Exception as exc:
        return {"error": exc}
    return {"provider_result": provider_result}


def patch_builder_node(state: RewriteState) -> dict[str, Any]:
    try:
        patch = build_patch(state["request"], state["provider_result"].text)
        usage = state["provider_result"].token_usage
        token_usage = TokenUsage(
            prompt_tokens=usage.get("prompt_tokens"),
            completion_tokens=usage.get("completion_tokens"),
            total_tokens=usage.get("total_tokens"),
            raw=usage,
        )
    except Exception as exc:
        return {"error": exc}
    return {"patch": patch, "token_usage": token_usage}


def response_builder_node(state: RewriteState) -> dict[str, Any]:
    try:
        patch = state["patch"]
        response = GenerationResponse(
            status="success",
            edit_kind=patch.edit_kind,
            summary=patch.summary,
            generated_text=state["provider_result"].text,
            patch=patch,
            warnings=patch.warnings,
            trace_id=state["request"].request_id,
            token_usage=state["token_usage"],
        )
    except Exception as exc:
        return {"error": exc}
    return {"response": response}


def save_trace_node(state: RewriteState) -> dict[str, Any]:
    runtime = state["runtime"]
    runtime.trace_store.save(build_success_trace_payload(state), trace_id=state["request"].request_id)
    return {"response": state["response"]}


def error_response_node(state: RewriteState) -> dict[str, Any]:
    request = state["request"]
    error = state.get("error") or RuntimeError("RewriteGraph failed.")
    response = GenerationResponse(
        status="error",
        edit_kind=None,
        summary="Generation failed; no edits were applied.",
        generated_text="",
        patch=None,
        warnings=[str(error)],
        trace_id=request.request_id,
    )
    state["runtime"].trace_store.save(
        {
            **build_trace_payload(state),
            "error": error_payload(error),
            "response": response.model_dump(),
        },
        trace_id=request.request_id,
    )
    return {"response": response}


def build_trace_payload(state: RewriteState) -> dict[str, Any]:
    request = state["request"]
    runtime = state["runtime"]
    endpoint = "/rewrite" if request.mode == "rewrite" else "/generate"
    return {
        **workflow_trace_base(
            graph="RewriteGraph",
            stages=["Prompt Builder", "Provider", "Patch Builder", "Response Builder", "Trace Payload"],
            request_payload=request.model_dump(),
            model=runtime.model,
            workflow="rewrite",
        ),
        "endpoint": endpoint,
        "prompt": state.get("prompt", []),
    }


def build_success_trace_payload(state: RewriteState) -> dict[str, Any]:
    return {
        **build_trace_payload(state),
        "provider_result": provider_result_payload(state["provider_result"], include_text=False),
        "patch_builder": {
            "patch": state["patch"].model_dump(),
        },
        "response": state["response"].model_dump(),
    }

