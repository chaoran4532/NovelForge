import json
from typing import Any


def load_json_object(raw_text: str) -> dict | None:
    text = raw_text.strip()
    if text.startswith("```"):
        text = text.removeprefix("```json").removeprefix("```").removesuffix("```").strip()
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start < 0 or end <= start:
            return None
        try:
            payload = json.loads(text[start : end + 1])
        except json.JSONDecodeError:
            return None
    return payload if isinstance(payload, dict) else None


def provider_result_payload(result, *, include_text: bool = True) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "model": result.model,
        "token_usage": result.token_usage,
        "raw": result.raw,
    }
    if include_text:
        payload["text"] = result.text
    return payload


def token_usage_from_dict(token_usage: dict):
    from novel_forge_server.schemas import TokenUsage

    return TokenUsage(
        prompt_tokens=token_usage.get("prompt_tokens"),
        completion_tokens=token_usage.get("completion_tokens"),
        total_tokens=token_usage.get("total_tokens"),
        raw=token_usage,
    )


def error_payload(error: Exception) -> dict[str, str]:
    return {
        "type": error.__class__.__name__,
        "message": str(error),
    }


def route_on_error(state: dict[str, Any], success_route: str, error_route: str = "error_response") -> str:
    if state.get("error"):
        return error_route
    return success_route


def workflow_trace_base(
    *,
    graph: str,
    stages: list[str],
    request_payload: dict[str, Any],
    model: str,
    workflow: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "request": request_payload,
        "runner": {
            "engine": "langgraph",
            "graph": graph,
        },
        "stages": stages,
        "model": model,
    }
    if workflow:
        payload["workflow"] = workflow
    return payload
