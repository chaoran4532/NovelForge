export type NovelForgeUiMode = "user" | "developer";
export type TraceLoadState = "idle" | "loading" | "loaded" | "error";
export type TracePayload = Record<string, unknown>;

export interface NovelForgeSettings {
  serverUrl: string;
  serverApiKey: string;
  defaultModelNote: string;
  maxOutputTokens: number;
  nearbyLineRadius: number;
  uiMode: NovelForgeUiMode;
}

export const DEFAULT_SETTINGS: NovelForgeSettings = {
  serverUrl: "http://127.0.0.1:8765",
  serverApiKey: "",
  defaultModelNote: "Configured on the local FastAPI server",
  maxOutputTokens: 6000,
  nearbyLineRadius: 20,
  uiMode: "user",
};

export interface CursorPosition {
  line: number;
  ch: number;
}

export interface TextRange {
  start: CursorPosition;
  end: CursorPosition;
}

export interface PatchOperation {
  type: "insert_text" | "replace_range" | "replace_unique_text";
  line?: number;
  ch?: number;
  start?: CursorPosition;
  end?: CursorPosition;
  old_text?: string;
  new_text?: string;
  text: string;
}

export interface Patch {
  patch_id: string;
  target_file: string;
  base_content_hash: string;
  edit_kind: "add" | "modify";
  summary: string;
  auto_apply: boolean;
  operations: PatchOperation[];
  warnings: string[];
  link_density: string;
}

export interface GenerationResponse {
  status: "success" | "error" | "partial_success";
  edit_kind?: "add" | "modify";
  summary: string;
  generated_text: string;
  patch: Patch | null;
  warnings: string[];
  trace_id: string;
  token_usage: TokenUsage;
  retrieval_context?: RetrieveContextResponse | null;
  planning_review?: PlanningReviewResult | null;
  proposal_suggestions: ProposalSuggestion[];
}

export interface TokenUsage {
  prompt_tokens?: number;
  completion_tokens?: number;
  total_tokens?: number;
  raw?: Record<string, unknown>;
}

export interface PlanningReviewResult {
  status: "pass" | "warning" | "fail";
  summary: string;
  warnings: string[];
  evidence_refs: string[];
  proposal_suggestions: ProposalSuggestion[];
  raw?: Record<string, unknown> | string | null;
}

export type ProposalType =
  | "planning_deviation"
  | "planning_asset_update"
  | "new_entity"
  | "new_alias"
  | "new_fact"
  | "new_relation";

export type ProposalStatus = "pending" | "accepted" | "rejected";
export type ProposalListStatus = ProposalStatus | "all";

export interface ProposalSuggestion {
  proposal_id?: number | null;
  proposal_type: ProposalType;
  target_path?: string | null;
  summary: string;
  rationale: string;
  risk_level: "low" | "medium" | "high";
  confidence?: number | null;
  evidence_refs: string[];
  payload: Record<string, unknown>;
}

export type AuthorizationDecision = "allow_once" | "allow_session" | "deny";

export interface ChatMessage {
  role: "user" | "assistant";
  content: string;
}

export interface AgentFileAction {
  action_id: string;
  type: "modify_file" | "create_file" | "create_folder" | "delete_file";
  target_path: string;
  summary: string;
  risk: "low" | "medium" | "high";
  base_content_hash?: string | null;
  old_text?: string | null;
  new_text?: string | null;
  content?: string | null;
}

export interface AgentContextFile {
  path: string;
  content: string;
  content_hash: string;
  reason: "active" | "mention" | "changed";
}

export interface AgentKnownContextFile {
  path: string;
  content_hash: string;
}

export interface AgentChatResponse {
  status: "success" | "error" | "partial_success";
  conversation_id: string;
  assistant_message: string;
  actions: AgentFileAction[];
  proposal_suggestions: ProposalSuggestion[];
  warnings: string[];
  trace_id: string;
  token_usage: TokenUsage;
  retrieval_context?: RetrieveContextResponse | null;
}

export interface AgentRouteResponse {
  status: "success" | "error" | "partial_success";
  route: "agent_chat" | "planning_expand" | "planning_reconcile" | "unsupported";
  planning_mode?: PlanningExpandMode | null;
  user_prompt: string;
  confidence?: number | null;
  reason: string;
  warnings: string[];
  trace_id: string;
  token_usage: TokenUsage;
}

export type PlanningExpandMode = "chapter_to_scene_list" | "scene_list_to_beats";

export interface PlanningExpandRequest {
  request_id: string;
  mode: PlanningExpandMode;
  current_file: string;
  current_file_content: string;
  current_file_hash: string;
  user_prompt: string;
  nearby_text: string;
  vault_files: string[];
  max_output_tokens?: number | null;
}

export interface PlanningReconcileRequest {
  request_id: string;
  current_file: string;
  current_file_content: string;
  current_file_hash: string;
  selection: string;
  nearby_text: string;
  user_prompt: string;
  vault_files: string[];
  max_output_tokens?: number | null;
}

export interface PlanningWorkflowResponse {
  status: "success" | "error" | "partial_success";
  assistant_message: string;
  actions: AgentFileAction[];
  proposal_suggestions: ProposalSuggestion[];
  warnings: string[];
  trace_id: string;
  token_usage: TokenUsage;
  retrieval_context?: RetrieveContextResponse | null;
}

export interface ProposalRecord {
  proposal_id: number;
  proposal_type: ProposalType;
  status: ProposalStatus;
  target_path?: string | null;
  summary: string;
  rationale: string;
  risk_level: "low" | "medium" | "high";
  confidence?: number | null;
  evidence_refs: string[];
  payload: Record<string, unknown>;
  accept_actions: AgentFileAction[];
  source_request_id?: string | null;
  source_trace_id?: string | null;
  source_endpoint?: string | null;
  warnings: string[];
  created_at: string;
  updated_at: string;
  decided_at?: string | null;
}

export interface ProposalListRequest {
  request_id: string;
  status: ProposalListStatus;
  proposal_type?: ProposalType | null;
  limit: number;
}

export interface ProposalListResponse {
  status: "success" | "error" | "partial_success";
  proposals: ProposalRecord[];
  warnings: string[];
  trace_id: string;
}

export interface ProposalDecisionRequest {
  request_id: string;
  proposal_id: number;
}

export interface ProposalDecisionResponse {
  status: "success" | "error" | "partial_success";
  proposal?: ProposalRecord | null;
  warnings: string[];
  trace_id: string;
}

export interface RetrieveContextSection {
  title: string;
  content: string;
  citations: string[];
}

export interface RetrieveContextHit {
  file_path: string;
  chunk_id?: number | null;
  score: number;
  sources: string[];
  reasons: string[];
  matched_entities: string[];
  snippet: string;
  metadata: Record<string, unknown>;
}

export interface PlanningContextAsset {
  id: number;
  file_id: number;
  file_path: string;
  asset_type: string;
  title: string;
  status: string;
  project_name?: string | null;
  volume_no?: number | null;
  chapter_no?: number | null;
  scene_no?: number | null;
  beat_no?: number | null;
  summary?: string | null;
  metadata: Record<string, unknown>;
  depth: number;
  direction: "seed" | "ancestor" | "descendant";
}

export interface RetrieveContextResponse {
  status: "success" | "error" | "partial_success";
  packed_context: string;
  sections: RetrieveContextSection[];
  hits: RetrieveContextHit[];
  planning_assets: PlanningContextAsset[];
  warnings: string[];
  trace_id: string;
}

export interface SyncFilePayload {
  path: string;
  content?: string | null;
  content_hash: string;
  mtime?: number | null;
  event: "upsert" | "delete";
}

export interface SyncRequest {
  request_id: string;
  vault_id?: string | null;
  files: SyncFilePayload[];
}

export interface SyncPlanResponse {
  status: "success" | "error" | "partial_success";
  files_to_upsert: number;
  files_to_delete: number;
  skipped_unchanged: number;
  estimated_chunks: number;
  estimated_entities: number;
  estimated_mentions: number;
  estimated_planning_assets: number;
  warnings: string[];
  trace_id: string;
}

export interface SyncApplyResponse {
  status: "success" | "error" | "partial_success";
  files_upserted: number;
  files_deleted: number;
  chunks_indexed: number;
  fts_chunks_indexed: number;
  vector_chunks_indexed: number;
  vector_chunks_deleted: number;
  vector_chunks_skipped: number;
  entities_upserted: number;
  mentions_indexed: number;
  planning_assets_indexed: number;
  planning_edges_indexed: number;
  skipped_unchanged: number;
  warnings: string[];
  trace_id: string;
}
