from typing import Literal

from pydantic import BaseModel, Field


Mode = Literal["continue", "rewrite"]
PlanningExpandMode = Literal["chapter_to_scene_list", "scene_list_to_beats"]
EditKind = Literal["add", "modify"]
PatchOperationType = Literal["insert_text", "replace_range", "replace_unique_text"]
ResponseStatus = Literal["success", "error", "partial_success"]
PlanningReviewStatus = Literal["pass", "warning", "fail"]
ChatRole = Literal["user", "assistant"]
AgentRoute = Literal["agent_chat", "planning_expand", "planning_reconcile", "unsupported"]
AgentActionType = Literal["modify_file", "create_file", "create_folder", "delete_file"]
ActionRisk = Literal["low", "medium", "high"]
SyncFileEvent = Literal["upsert", "delete"]
ProposalType = Literal[
    "planning_deviation",
    "planning_asset_update",
    "new_entity",
    "new_alias",
    "new_fact",
    "new_relation",
]
ProposalStatus = Literal["pending", "accepted", "rejected"]
ProposalListStatus = Literal["pending", "accepted", "rejected", "all"]


class CursorPosition(BaseModel):
    line: int = Field(ge=0)
    ch: int = Field(ge=0)


class TextRange(BaseModel):
    start: CursorPosition
    end: CursorPosition


class WritePolicy(BaseModel):
    allow_patch: bool = True
    allow_new_entity_proposal: bool = False
    allow_fact_update_proposal: bool = False
    link_density: Literal["none", "light", "standard", "dense"] = "light"


class GenerationRequest(BaseModel):
    request_id: str
    current_file: str
    cursor_position: CursorPosition
    selection: str = ""
    nearby_text: str = ""
    user_prompt: str = ""
    mode: Mode
    write_policy: WritePolicy = Field(default_factory=WritePolicy)
    base_content_hash: str
    selection_range: TextRange | None = None
    max_output_tokens: int | None = None


class PatchOperation(BaseModel):
    type: PatchOperationType
    line: int | None = None
    ch: int | None = None
    start: CursorPosition | None = None
    end: CursorPosition | None = None
    old_text: str | None = None
    new_text: str | None = None
    text: str


class Patch(BaseModel):
    patch_id: str
    target_file: str
    base_content_hash: str
    edit_kind: EditKind
    summary: str
    auto_apply: bool = True
    operations: list[PatchOperation]
    warnings: list[str] = Field(default_factory=list)
    link_density: str = "light"


class TokenUsage(BaseModel):
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    raw: dict | None = None


class PlanningReviewResult(BaseModel):
    status: PlanningReviewStatus
    summary: str = ""
    warnings: list[str] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)
    proposal_suggestions: list["ProposalSuggestion"] = Field(default_factory=list)
    raw: dict | str | None = None


class ProposalSuggestion(BaseModel):
    proposal_id: int | None = None
    proposal_type: ProposalType
    target_path: str | None = None
    summary: str
    rationale: str = ""
    risk_level: ActionRisk = "medium"
    confidence: float | None = Field(default=None, ge=0, le=1)
    evidence_refs: list[str] = Field(default_factory=list)
    payload: dict = Field(default_factory=dict)


class GenerationResponse(BaseModel):
    status: ResponseStatus
    edit_kind: EditKind | None = None
    summary: str = ""
    generated_text: str
    patch: Patch | None = None
    warnings: list[str] = Field(default_factory=list)
    trace_id: str
    token_usage: TokenUsage = Field(default_factory=TokenUsage)
    retrieval_context: "RetrieveContextResponse | None" = None
    planning_review: PlanningReviewResult | None = None
    proposal_suggestions: list[ProposalSuggestion] = Field(default_factory=list)


class TraceGetRequest(BaseModel):
    trace_id: str


class ChatMessage(BaseModel):
    role: ChatRole
    content: str


class AgentFileAction(BaseModel):
    action_id: str
    type: AgentActionType
    target_path: str
    summary: str
    risk: ActionRisk = "medium"
    base_content_hash: str | None = None
    old_text: str | None = None
    new_text: str | None = None
    content: str | None = None


class AgentContextFile(BaseModel):
    path: str
    content: str | None = None
    content_hash: str
    reason: Literal["active", "mention", "changed"] = "mention"


class AgentKnownContextFile(BaseModel):
    path: str
    content_hash: str


class AgentChatRequest(BaseModel):
    request_id: str
    conversation_id: str | None = None
    messages: list[ChatMessage]
    current_file: str | None = None
    active_file_content: str | None = None
    active_file_hash: str | None = None
    context_files: list[AgentContextFile] = Field(default_factory=list)
    known_context_files: list[AgentKnownContextFile] = Field(default_factory=list)
    selection: str = ""
    nearby_text: str = ""
    vault_files: list[str] = Field(default_factory=list)
    max_output_tokens: int | None = None


class AgentChatResponse(BaseModel):
    status: ResponseStatus
    conversation_id: str
    assistant_message: str
    actions: list[AgentFileAction] = Field(default_factory=list)
    proposal_suggestions: list[ProposalSuggestion] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    trace_id: str
    token_usage: TokenUsage = Field(default_factory=TokenUsage)
    retrieval_context: "RetrieveContextResponse | None" = None


class AgentRouteResponse(BaseModel):
    status: ResponseStatus
    route: AgentRoute = "agent_chat"
    planning_mode: PlanningExpandMode | None = None
    user_prompt: str = ""
    confidence: float | None = Field(default=None, ge=0, le=1)
    reason: str = ""
    warnings: list[str] = Field(default_factory=list)
    trace_id: str
    token_usage: TokenUsage = Field(default_factory=TokenUsage)


class PlanningExpandRequest(BaseModel):
    request_id: str
    mode: PlanningExpandMode
    current_file: str
    current_file_content: str
    current_file_hash: str
    user_prompt: str = ""
    nearby_text: str = ""
    vault_files: list[str] = Field(default_factory=list)
    max_output_tokens: int | None = None


class PlanningReconcileRequest(BaseModel):
    request_id: str
    current_file: str
    current_file_content: str
    current_file_hash: str
    selection: str = ""
    nearby_text: str = ""
    user_prompt: str = ""
    vault_files: list[str] = Field(default_factory=list)
    max_output_tokens: int | None = None


class PlanningWorkflowResponse(BaseModel):
    status: ResponseStatus
    assistant_message: str
    actions: list[AgentFileAction] = Field(default_factory=list)
    proposal_suggestions: list[ProposalSuggestion] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    trace_id: str
    token_usage: TokenUsage = Field(default_factory=TokenUsage)
    retrieval_context: "RetrieveContextResponse | None" = None


class ProposalRecord(BaseModel):
    proposal_id: int
    proposal_type: ProposalType
    status: ProposalStatus
    target_path: str | None = None
    summary: str
    rationale: str = ""
    risk_level: ActionRisk = "medium"
    confidence: float | None = Field(default=None, ge=0, le=1)
    evidence_refs: list[str] = Field(default_factory=list)
    payload: dict = Field(default_factory=dict)
    accept_actions: list[AgentFileAction] = Field(default_factory=list)
    source_request_id: str | None = None
    source_trace_id: str | None = None
    source_endpoint: str | None = None
    warnings: list[str] = Field(default_factory=list)
    created_at: str
    updated_at: str
    decided_at: str | None = None


class ProposalListRequest(BaseModel):
    request_id: str
    status: ProposalListStatus = "pending"
    proposal_type: ProposalType | None = None
    limit: int = Field(default=100, ge=1, le=500)


class ProposalListResponse(BaseModel):
    status: ResponseStatus
    proposals: list[ProposalRecord] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    trace_id: str


class ProposalDecisionRequest(BaseModel):
    request_id: str
    proposal_id: int = Field(ge=1)


class ProposalDecisionResponse(BaseModel):
    status: ResponseStatus
    proposal: ProposalRecord | None = None
    warnings: list[str] = Field(default_factory=list)
    trace_id: str


class SyncFilePayload(BaseModel):
    path: str
    content: str | None = None
    content_hash: str
    mtime: float | None = None
    event: SyncFileEvent = "upsert"


class SyncRequest(BaseModel):
    request_id: str
    vault_id: str | None = None
    files: list[SyncFilePayload] = Field(default_factory=list)


class SyncPlanResponse(BaseModel):
    status: ResponseStatus
    files_to_upsert: int = 0
    files_to_delete: int = 0
    skipped_unchanged: int = 0
    estimated_chunks: int = 0
    estimated_entities: int = 0
    estimated_mentions: int = 0
    estimated_planning_assets: int = 0
    warnings: list[str] = Field(default_factory=list)
    trace_id: str


class SyncApplyResponse(BaseModel):
    status: ResponseStatus
    files_upserted: int = 0
    files_deleted: int = 0
    chunks_indexed: int = 0
    fts_chunks_indexed: int = 0
    vector_chunks_indexed: int = 0
    vector_chunks_deleted: int = 0
    vector_chunks_skipped: int = 0
    entities_upserted: int = 0
    mentions_indexed: int = 0
    planning_assets_indexed: int = 0
    planning_edges_indexed: int = 0
    skipped_unchanged: int = 0
    warnings: list[str] = Field(default_factory=list)
    trace_id: str


class PlanningContextRequest(BaseModel):
    request_id: str
    current_file: str | None = None
    asset_id: int | None = None
    project_name: str | None = None
    volume_no: int | None = Field(default=None, ge=0)
    chapter_no: int | None = Field(default=None, ge=0)
    scene_no: int | None = Field(default=None, ge=0)
    beat_no: int | None = Field(default=None, ge=0)
    include_descendants: bool = False
    max_depth: int = Field(default=4, ge=0, le=8)
    max_assets: int = Field(default=20, ge=1, le=100)


class PlanningContextAsset(BaseModel):
    id: int
    file_id: int
    file_path: str
    asset_type: str
    title: str
    status: str
    project_name: str | None = None
    volume_no: int | None = None
    chapter_no: int | None = None
    scene_no: int | None = None
    beat_no: int | None = None
    summary: str | None = None
    metadata: dict = Field(default_factory=dict)
    depth: int = 0
    direction: Literal["seed", "ancestor", "descendant"] = "seed"


class PlanningContextEdge(BaseModel):
    id: int
    source_asset_id: int | None = None
    target_asset_id: int | None = None
    source_entity_id: int | None = None
    target_entity_id: int | None = None
    relation_type: str
    weight: float = 1.0
    confidence: float = 1.0
    source_type: str | None = None


class PlanningContextResponse(BaseModel):
    status: ResponseStatus
    seed_assets: list[PlanningContextAsset] = Field(default_factory=list)
    assets: list[PlanningContextAsset] = Field(default_factory=list)
    edges: list[PlanningContextEdge] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    trace_id: str


class FTSSearchRequest(BaseModel):
    request_id: str
    query: str = Field(min_length=1)
    limit: int = Field(default=10, ge=1, le=50)
    file_path_prefix: str | None = None
    source_types: list[str] = Field(default_factory=list)


class FTSSearchResult(BaseModel):
    chunk_id: int
    file_id: int
    file_path: str
    heading: str | None = None
    start_line: int | None = None
    end_line: int | None = None
    source_type: str | None = None
    text: str
    snippet: str
    score: float
    matched_entities: list[str] = Field(default_factory=list)


class FTSSearchResponse(BaseModel):
    status: ResponseStatus
    results: list[FTSSearchResult] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    trace_id: str


class VectorSearchRequest(BaseModel):
    request_id: str
    query: str = Field(min_length=1)
    limit: int = Field(default=10, ge=1, le=50)
    file_path_prefix: str | None = None
    source_types: list[str] = Field(default_factory=list)
    entity_ids: list[int] = Field(default_factory=list)
    project_name: str | None = None
    volume_no: int | None = Field(default=None, ge=0)
    chapter_no: int | None = Field(default=None, ge=0)
    scene_no: int | None = Field(default=None, ge=0)
    beat_no: int | None = Field(default=None, ge=0)
    planning_asset_id: int | None = Field(default=None, ge=1)
    asset_type: str | None = None


class VectorSearchResult(BaseModel):
    chunk_id: int
    file_id: int
    file_path: str
    heading: str | None = None
    start_line: int | None = None
    end_line: int | None = None
    source_type: str | None = None
    text: str
    distance: float
    score: float
    metadata: dict = Field(default_factory=dict)
    matched_entities: list[str] = Field(default_factory=list)


class VectorSearchResponse(BaseModel):
    status: ResponseStatus
    results: list[VectorSearchResult] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    trace_id: str


class RetrieveContextRequest(BaseModel):
    request_id: str
    query: str = ""
    current_file: str | None = None
    selection: str = ""
    nearby_text: str = ""
    limit: int = Field(default=12, ge=1, le=50)
    max_context_chars: int = Field(default=10000, ge=1000, le=50000)
    include_debug: bool = True
    file_path_prefix: str | None = None
    source_types: list[str] = Field(default_factory=list)
    project_name: str | None = None
    volume_no: int | None = Field(default=None, ge=0)
    chapter_no: int | None = Field(default=None, ge=0)
    scene_no: int | None = Field(default=None, ge=0)
    beat_no: int | None = Field(default=None, ge=0)


class RetrieveContextSection(BaseModel):
    title: str
    content: str
    citations: list[str] = Field(default_factory=list)


class RetrieveContextHit(BaseModel):
    file_path: str
    chunk_id: int | None = None
    score: float
    sources: list[str] = Field(default_factory=list)
    reasons: list[str] = Field(default_factory=list)
    matched_entities: list[str] = Field(default_factory=list)
    snippet: str
    metadata: dict = Field(default_factory=dict)


class RetrieveContextResponse(BaseModel):
    status: ResponseStatus
    packed_context: str
    sections: list[RetrieveContextSection] = Field(default_factory=list)
    hits: list[RetrieveContextHit] = Field(default_factory=list)
    planning_assets: list[PlanningContextAsset] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    trace_id: str


class ConsistencyCheckRequest(BaseModel):
    request_id: str
    text: str = Field(min_length=1, max_length=20000)
    current_file: str | None = None
    scope: Literal["selection", "paragraph", "chapter"] = "paragraph"
    max_output_tokens: int | None = None


class ConsistencyConflict(BaseModel):
    severity: Literal["critical", "warning", "info"] = "warning"
    claim: str
    conflict_type: Literal["fact_contradiction", "timeline_issue", "entity_inconsistency", "planning_deviation", "other"]
    description: str = ""
    evidence_refs: list[str] = Field(default_factory=list)


class ConsistencyCheckResponse(BaseModel):
    status: ResponseStatus
    conflicts: list[ConsistencyConflict] = Field(default_factory=list)
    proposal_suggestions: list[ProposalSuggestion] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    trace_id: str
    token_usage: TokenUsage = Field(default_factory=TokenUsage)
    retrieval_context: RetrieveContextResponse | None = None
