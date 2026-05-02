from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware

from .agent import build_agent_messages, parse_agent_response
from .config import Settings, get_settings
from .patches import build_patch
from .prompts import build_messages
from .providers import OpenAIProvider
from .schemas import AgentChatRequest, AgentChatResponse, GenerationRequest, GenerationResponse, TokenUsage, TraceGetRequest
from .trace_store import TraceStore


app = FastAPI(title="NovelForge Local Server", version="0.1.0")
AGENT_CHAT_MIN_OUTPUT_TOKENS = 6000

settings = get_settings()
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_allow_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def require_api_key(
    x_novelforge_key: str | None = Header(default=None),
    app_settings: Settings = Depends(get_settings),
) -> None:
    if app_settings.api_key and x_novelforge_key != app_settings.api_key:
        raise HTTPException(status_code=401, detail="Invalid X-NovelForge-Key header.")


def get_trace_store(app_settings: Settings = Depends(get_settings)) -> TraceStore:
    return TraceStore(app_settings.trace_dir)


@app.get("/health")
async def health(app_settings: Settings = Depends(get_settings)) -> dict:
    return {
        "status": "ok",
        "service": "novel-forge-server",
        "model": app_settings.openai_model,
        "provider": "openai-compatible",
        "has_openai_api_key": bool(app_settings.openai_api_key),
        "openai_base_url": app_settings.openai_base_url,
        "trace_dir": str(app_settings.trace_dir),
    }


@app.post("/generate", response_model=GenerationResponse, dependencies=[Depends(require_api_key)])
async def generate(
    request: GenerationRequest,
    app_settings: Settings = Depends(get_settings),
    trace_store: TraceStore = Depends(get_trace_store),
) -> GenerationResponse:
    return await _run_generation(request, app_settings, trace_store)


@app.post("/rewrite", response_model=GenerationResponse, dependencies=[Depends(require_api_key)])
async def rewrite(
    request: GenerationRequest,
    app_settings: Settings = Depends(get_settings),
    trace_store: TraceStore = Depends(get_trace_store),
) -> GenerationResponse:
    normalized = request.model_copy(update={"mode": "rewrite"})
    return await _run_generation(normalized, app_settings, trace_store)


@app.post("/trace/get", dependencies=[Depends(require_api_key)])
async def get_trace(
    request: TraceGetRequest,
    trace_store: TraceStore = Depends(get_trace_store),
) -> dict:
    trace = trace_store.get(request.trace_id)
    if trace is None:
        raise HTTPException(status_code=404, detail="Trace not found.")
    return trace


@app.post("/agent/chat", response_model=AgentChatResponse, dependencies=[Depends(require_api_key)])
async def agent_chat(
    request: AgentChatRequest,
    app_settings: Settings = Depends(get_settings),
    trace_store: TraceStore = Depends(get_trace_store),
) -> AgentChatResponse:
    messages = build_agent_messages(request)
    max_output_tokens = max(
        request.max_output_tokens or app_settings.max_output_tokens,
        AGENT_CHAT_MIN_OUTPUT_TOKENS,
    )
    trace_payload = {
        "request": request.model_dump(),
        "prompt": messages,
        "model": app_settings.openai_model,
    }

    try:
        provider = OpenAIProvider(
            api_key=app_settings.openai_api_key,
            base_url=app_settings.openai_base_url,
        )
        provider_result = await provider.generate(
            messages,
            model=app_settings.openai_model,
            max_output_tokens=max_output_tokens,
            temperature=0.2,
        )
        response = parse_agent_response(
            request,
            provider_result.text,
            token_usage=provider_result.token_usage,
            trace_id=request.request_id,
        )
        trace_store.save(
            {
                **trace_payload,
                "provider_result": {
                    "model": provider_result.model,
                    "text": provider_result.text,
                    "token_usage": provider_result.token_usage,
                },
                "response": response.model_dump(),
            },
            trace_id=request.request_id,
        )
        return response
    except Exception as exc:
        response = AgentChatResponse(
            status="error",
            conversation_id=request.conversation_id or request.request_id,
            assistant_message="Agent 请求失败，没有生成文件操作。",
            actions=[],
            warnings=[str(exc)],
            trace_id=request.request_id,
        )
        trace_store.save(
            {
                **trace_payload,
                "error": {
                    "type": exc.__class__.__name__,
                    "message": str(exc),
                },
                "response": response.model_dump(),
            },
            trace_id=request.request_id,
        )
        return response


async def _run_generation(
    request: GenerationRequest,
    app_settings: Settings,
    trace_store: TraceStore,
) -> GenerationResponse:
    messages = build_messages(request)
    max_output_tokens = request.max_output_tokens or app_settings.max_output_tokens
    trace_payload = {
        "request": request.model_dump(),
        "prompt": messages,
        "model": app_settings.openai_model,
    }

    try:
        provider = OpenAIProvider(
            api_key=app_settings.openai_api_key,
            base_url=app_settings.openai_base_url,
        )
        provider_result = await provider.generate(
            messages,
            model=app_settings.openai_model,
            max_output_tokens=max_output_tokens,
        )
        patch = build_patch(request, provider_result.text)
        token_usage = TokenUsage(
            prompt_tokens=provider_result.token_usage.get("prompt_tokens"),
            completion_tokens=provider_result.token_usage.get("completion_tokens"),
            total_tokens=provider_result.token_usage.get("total_tokens"),
            raw=provider_result.token_usage,
        )
        response = GenerationResponse(
            status="success",
            edit_kind=patch.edit_kind,
            summary=patch.summary,
            generated_text=provider_result.text,
            patch=patch,
            warnings=patch.warnings,
            trace_id=request.request_id,
            token_usage=token_usage,
        )
        trace_store.save(
            {
                **trace_payload,
                "provider_result": {
                    "model": provider_result.model,
                    "token_usage": provider_result.token_usage,
                },
                "response": response.model_dump(),
            },
            trace_id=request.request_id,
        )
        return response
    except Exception as exc:
        response = GenerationResponse(
            status="error",
            edit_kind=None,
            summary="Generation failed; no edits were applied.",
            generated_text="",
            patch=None,
            warnings=[str(exc)],
            trace_id=request.request_id,
        )
        trace_store.save(
            {
                **trace_payload,
                "error": {
                    "type": exc.__class__.__name__,
                    "message": str(exc),
                },
                "response": response.model_dump(),
            },
            trace_id=request.request_id,
        )
        return response
