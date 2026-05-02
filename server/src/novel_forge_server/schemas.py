from typing import Literal

from pydantic import BaseModel, Field


Mode = Literal["continue", "rewrite"]
EditKind = Literal["add", "modify"]
PatchOperationType = Literal["insert_text", "replace_range", "replace_unique_text"]
ResponseStatus = Literal["success", "error", "partial_success"]
ChatRole = Literal["user", "assistant"]
AgentActionType = Literal["modify_file", "create_file", "create_folder", "delete_file"]
ActionRisk = Literal["low", "medium", "high"]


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


class GenerationResponse(BaseModel):
    status: ResponseStatus
    edit_kind: EditKind | None = None
    summary: str = ""
    generated_text: str
    patch: Patch | None = None
    warnings: list[str] = Field(default_factory=list)
    trace_id: str
    token_usage: TokenUsage = Field(default_factory=TokenUsage)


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
    warnings: list[str] = Field(default_factory=list)
    trace_id: str
    token_usage: TokenUsage = Field(default_factory=TokenUsage)
