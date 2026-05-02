export interface NovelForgeSettings {
  serverUrl: string;
  serverApiKey: string;
  defaultModelNote: string;
  maxOutputTokens: number;
  nearbyLineRadius: number;
}

export const DEFAULT_SETTINGS: NovelForgeSettings = {
  serverUrl: "http://127.0.0.1:8765",
  serverApiKey: "",
  defaultModelNote: "Configured on the local FastAPI server",
  maxOutputTokens: 6000,
  nearbyLineRadius: 20,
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
}

export interface TokenUsage {
  prompt_tokens?: number;
  completion_tokens?: number;
  total_tokens?: number;
  raw?: Record<string, unknown>;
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
  warnings: string[];
  trace_id: string;
  token_usage: TokenUsage;
}
