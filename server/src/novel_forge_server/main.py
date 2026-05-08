from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware

from .agent import build_agent_messages, parse_agent_response
from .config import Settings, get_settings
from .continue_writing import run_continue_writing_graph
from .index_store import SQLiteIndexStore
from .patches import build_patch
from .planning_workflow import run_planning_expand_workflow, run_planning_reconcile_workflow
from .prompts import build_messages
from .providers import OpenAIProvider
from .retrieval import HybridRetriever
from .schemas import (
    AgentChatRequest,
    AgentChatResponse,
    FTSSearchRequest,
    FTSSearchResponse,
    GenerationRequest,
    GenerationResponse,
    PlanningContextRequest,
    PlanningContextResponse,
    PlanningExpandRequest,
    PlanningReconcileRequest,
    PlanningWorkflowResponse,
    RetrieveContextRequest,
    RetrieveContextResponse,
    SyncApplyResponse,
    SyncPlanResponse,
    SyncRequest,
    TokenUsage,
    TraceGetRequest,
    VectorSearchRequest,
    VectorSearchResponse,
)
from .trace_store import TraceStore
from .vector_index import ChromaVectorIndex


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
        "index_db_path": str(app_settings.index_db_path),
        "vector_index_enabled": app_settings.vector_index_enabled,
        "chroma_path": str(app_settings.chroma_path),
        "chroma_collection": app_settings.chroma_collection,
        "has_dedicated_embedding_api_key": bool(app_settings.embedding_api_key),
        "has_embedding_api_key": bool(app_settings.embedding_api_key or app_settings.openai_api_key),
        "embedding_base_url": app_settings.embedding_base_url or app_settings.openai_base_url,
        "embedding_model": app_settings.embedding_model,
    }


@app.post("/sync/plan", response_model=SyncPlanResponse, dependencies=[Depends(require_api_key)])
async def sync_plan(
    request: SyncRequest,
    app_settings: Settings = Depends(get_settings),
    trace_store: TraceStore = Depends(get_trace_store),
) -> SyncPlanResponse:
    response = SQLiteIndexStore(app_settings.index_db_path).plan(request)
    trace_store.save(
        {
            "request": request.model_dump(),
            "response": response.model_dump(),
            "index_db_path": str(app_settings.index_db_path),
        },
        trace_id=request.request_id,
    )
    return response


@app.post("/sync/apply", response_model=SyncApplyResponse, dependencies=[Depends(require_api_key)])
async def sync_apply(
    request: SyncRequest,
    app_settings: Settings = Depends(get_settings),
    trace_store: TraceStore = Depends(get_trace_store),
) -> SyncApplyResponse:
    response = SQLiteIndexStore(app_settings.index_db_path).apply(request)
    if app_settings.vector_index_enabled and (response.files_upserted > 0 or response.files_deleted > 0):
        if not embedding_api_key(app_settings):
            response = response.model_copy(
                update={
                    "status": "partial_success",
                    "vector_chunks_skipped": response.chunks_indexed,
                    "warnings": [
                        *response.warnings,
                        "Vector indexing skipped: NOVEL_FORGE_EMBEDDING_API_KEY is not configured.",
                    ],
                }
            )
        else:
            try:
                vector_index = build_vector_index(app_settings)
                vector_result = await vector_index.sync_files(request.files)
                vector_warnings = vector_result.warning_list
                response = response.model_copy(
                    update={
                        "status": "partial_success" if vector_warnings else response.status,
                        "vector_chunks_indexed": vector_result.chunks_indexed,
                        "vector_chunks_deleted": vector_result.chunks_deleted,
                        "vector_chunks_skipped": vector_result.chunks_skipped,
                        "warnings": [*response.warnings, *vector_warnings],
                    }
                )
            except Exception as exc:
                response = response.model_copy(
                    update={
                        "status": "partial_success",
                        "vector_chunks_skipped": response.chunks_indexed,
                        "warnings": [*response.warnings, f"Vector indexing skipped: {exc}"],
                    }
                )
    trace_store.save(
        {
            "request": request.model_dump(),
            "response": response.model_dump(),
            "index_db_path": str(app_settings.index_db_path),
        },
        trace_id=request.request_id,
    )
    return response


@app.post("/retrieve/planning-context", response_model=PlanningContextResponse, dependencies=[Depends(require_api_key)])
async def retrieve_planning_context(
    request: PlanningContextRequest,
    app_settings: Settings = Depends(get_settings),
    trace_store: TraceStore = Depends(get_trace_store),
) -> PlanningContextResponse:
    response = SQLiteIndexStore(app_settings.index_db_path).retrieve_planning_context(request)
    trace_store.save(
        {
            "request": request.model_dump(),
            "response": response.model_dump(),
            "index_db_path": str(app_settings.index_db_path),
        },
        trace_id=request.request_id,
    )
    return response


@app.post("/search_fts", response_model=FTSSearchResponse, dependencies=[Depends(require_api_key)])
async def search_fts(
    request: FTSSearchRequest,
    app_settings: Settings = Depends(get_settings),
    trace_store: TraceStore = Depends(get_trace_store),
) -> FTSSearchResponse:
    response = SQLiteIndexStore(app_settings.index_db_path).search_fts(request)
    trace_store.save(
        {
            "request": request.model_dump(),
            "response": response.model_dump(),
            "index_db_path": str(app_settings.index_db_path),
        },
        trace_id=request.request_id,
    )
    return response


@app.post("/search_vector", response_model=VectorSearchResponse, dependencies=[Depends(require_api_key)])
async def search_vector(
    request: VectorSearchRequest,
    app_settings: Settings = Depends(get_settings),
    trace_store: TraceStore = Depends(get_trace_store),
) -> VectorSearchResponse:
    try:
        response = await build_vector_index(app_settings).search(request)
    except Exception as exc:
        response = VectorSearchResponse(
            status="partial_success",
            results=[],
            warnings=[f"Vector search failed: {exc}"],
            trace_id=request.request_id,
        )
    trace_store.save(
        {
            "request": request.model_dump(),
            "response": response.model_dump(),
            "index_db_path": str(app_settings.index_db_path),
            "chroma_path": str(app_settings.chroma_path),
            "chroma_collection": app_settings.chroma_collection,
        },
        trace_id=request.request_id,
    )
    return response


@app.post("/retrieve/context", response_model=RetrieveContextResponse, dependencies=[Depends(require_api_key)])
async def retrieve_context(
    request: RetrieveContextRequest,
    app_settings: Settings = Depends(get_settings),
    trace_store: TraceStore = Depends(get_trace_store),
) -> RetrieveContextResponse:
    response = await build_hybrid_retriever(app_settings).retrieve(request)
    trace_store.save(
        {
            "request": request.model_dump(),
            "response": response.model_dump(),
            "index_db_path": str(app_settings.index_db_path),
            "chroma_path": str(app_settings.chroma_path),
            "chroma_collection": app_settings.chroma_collection,
        },
        trace_id=request.request_id,
    )
    return response


@app.post("/planning/expand", response_model=PlanningWorkflowResponse, dependencies=[Depends(require_api_key)])
async def planning_expand(
    request: PlanningExpandRequest,
    app_settings: Settings = Depends(get_settings),
    trace_store: TraceStore = Depends(get_trace_store),
) -> PlanningWorkflowResponse:
    provider = OpenAIProvider(
        api_key=app_settings.openai_api_key,
        base_url=app_settings.openai_base_url,
    )
    return await run_planning_expand_workflow(
        request,
        provider=provider,
        retriever=build_hybrid_retriever(app_settings),
        model=app_settings.openai_model,
        max_output_tokens=request.max_output_tokens or app_settings.max_output_tokens,
        trace_store=trace_store,
    )


@app.post("/planning/reconcile", response_model=PlanningWorkflowResponse, dependencies=[Depends(require_api_key)])
async def planning_reconcile(
    request: PlanningReconcileRequest,
    app_settings: Settings = Depends(get_settings),
    trace_store: TraceStore = Depends(get_trace_store),
) -> PlanningWorkflowResponse:
    provider = OpenAIProvider(
        api_key=app_settings.openai_api_key,
        base_url=app_settings.openai_base_url,
    )
    return await run_planning_reconcile_workflow(
        request,
        provider=provider,
        retriever=build_hybrid_retriever(app_settings),
        model=app_settings.openai_model,
        max_output_tokens=request.max_output_tokens or app_settings.max_output_tokens,
        trace_store=trace_store,
    )


@app.post("/generate", response_model=GenerationResponse, dependencies=[Depends(require_api_key)])
async def generate(
    request: GenerationRequest,
    app_settings: Settings = Depends(get_settings),
    trace_store: TraceStore = Depends(get_trace_store),
) -> GenerationResponse:
    if request.mode == "continue":
        return await _run_continue_generation(request, app_settings, trace_store)
    return await _run_generation(request, app_settings, trace_store)


@app.post("/rewrite", response_model=GenerationResponse, dependencies=[Depends(require_api_key)])
async def rewrite(
    request: GenerationRequest,
    app_settings: Settings = Depends(get_settings),
    trace_store: TraceStore = Depends(get_trace_store),
) -> GenerationResponse:
    normalized = request.model_copy(update={"mode": "rewrite"})
    return await _run_generation(normalized, app_settings, trace_store)


def build_vector_index(app_settings: Settings) -> ChromaVectorIndex:
    api_key = embedding_api_key(app_settings)
    provider = (
        OpenAIProvider(
            api_key=api_key,
            base_url=embedding_base_url(app_settings),
        )
        if api_key
        else None
    )
    return ChromaVectorIndex(
        db_path=app_settings.index_db_path,
        chroma_path=app_settings.chroma_path,
        collection_name=app_settings.chroma_collection,
        embedding_provider=provider,
        embedding_model=app_settings.embedding_model,
        batch_size=app_settings.embedding_batch_size,
    )


def build_hybrid_retriever(app_settings: Settings) -> HybridRetriever:
    vector_index = None
    if app_settings.vector_index_enabled and embedding_api_key(app_settings):
        vector_index = build_vector_index(app_settings)
    return HybridRetriever(SQLiteIndexStore(app_settings.index_db_path), vector_index)


def embedding_api_key(app_settings: Settings) -> str | None:
    return app_settings.embedding_api_key or app_settings.openai_api_key


def embedding_base_url(app_settings: Settings) -> str | None:
    return app_settings.embedding_base_url or app_settings.openai_base_url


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
    retrieval_context = await build_hybrid_retriever(app_settings).retrieve(
        RetrieveContextRequest(
            request_id=request.request_id,
            query=last_user_message(request),
            current_file=request.current_file,
            selection=request.selection,
            nearby_text=request.nearby_text,
            limit=12,
            max_context_chars=10000,
            include_debug=True,
        )
    )
    messages = build_agent_messages(request, retrieval_context)
    max_output_tokens = max(
        request.max_output_tokens or app_settings.max_output_tokens,
        AGENT_CHAT_MIN_OUTPUT_TOKENS,
    )
    trace_payload = {
        "request": request.model_dump(),
        "retrieval_context": retrieval_context.model_dump(),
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
        response = response.model_copy(update={"retrieval_context": retrieval_context})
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
            retrieval_context=retrieval_context,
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


def last_user_message(request: AgentChatRequest) -> str:
    for message in reversed(request.messages):
        if message.role == "user":
            return message.content
    return ""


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


async def _run_continue_generation(
    request: GenerationRequest,
    app_settings: Settings,
    trace_store: TraceStore,
) -> GenerationResponse:
    try:
        provider = OpenAIProvider(
            api_key=app_settings.openai_api_key,
            base_url=app_settings.openai_base_url,
        )
        return await run_continue_writing_graph(
            request,
            provider=provider,
            retriever=build_hybrid_retriever(app_settings),
            model=app_settings.openai_model,
            max_output_tokens=request.max_output_tokens or app_settings.max_output_tokens,
            trace_store=trace_store,
        )
    except Exception as exc:
        response = GenerationResponse(
            status="error",
            edit_kind=None,
            summary="ContinueWritingGraph failed; no edits were applied.",
            generated_text="",
            patch=None,
            warnings=[str(exc)],
            trace_id=request.request_id,
        )
        trace_store.save(
            {
                "request": request.model_dump(),
                "error": {
                    "type": exc.__class__.__name__,
                    "message": str(exc),
                },
                "response": response.model_dump(),
            },
            trace_id=request.request_id,
        )
        return response
