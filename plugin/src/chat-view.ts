import { Editor, ItemView, MarkdownView, Notice, setIcon, Setting, TFile, WorkspaceLeaf } from "obsidian";

import type NovelForgePlugin from "./main";
import { NovelForgeApi } from "./api";
import {
  actionToToolCall,
  applyFileAction,
  authorizationKeyForAction,
  getToolSummary,
  NovelForgeToolCall,
} from "./file-ops";
import { getProjectRootLabel, runProjectInitialization } from "./project-init";
import {
  AgentChatResponse,
  AgentContextFile,
  AgentKnownContextFile,
  ChatMessage,
  RetrieveContextResponse,
  TokenUsage,
} from "./types";
import { getNearbyText, randomId, sha256 } from "./utils";

export const VIEW_TYPE_NOVEL_FORGE_CHAT = "novel-forge-chat";

interface MentionSuggestState {
  start: number;
  end: number;
  query: string;
  selectedIndex: number;
  items: TFile[];
}

interface ViewChatMessage extends ChatMessage {
  id: string;
  timestamp: number;
  toolCalls?: NovelForgeToolCall[];
  warnings?: string[];
  traceId?: string | null;
  tokenUsage?: TokenUsage;
  retrievalContext?: RetrieveContextResponse | null;
  durationMs?: number;
  isPending?: boolean;
}

type NovelForgeStreamChunk =
  | { type: "text"; content: string }
  | { type: "tool_calls"; toolCalls: NovelForgeToolCall[] }
  | { type: "notice"; content: string; level: "info" | "warning" }
  | { type: "usage"; usage: TokenUsage }
  | { type: "retrieval"; retrievalContext: RetrieveContextResponse | null }
  | { type: "trace"; traceId: string | null }
  | { type: "done" };

interface ActionRenderState {
  status: "rejected" | "applying" | "applied" | "failed";
  message: string;
}

export class NovelForgeChatView extends ItemView {
  private messages: ViewChatMessage[] = [];
  private conversationId: string | null = null;
  private fileContextCache = new Map<string, AgentKnownContextFile>();
  private actionStates = new Map<string, ActionRenderState>();
  private messagesEl: HTMLElement;
  private inputEl: HTMLTextAreaElement;
  private mentionSuggestEl: HTMLElement;
  private contextRowEl: HTMLElement;
  private sendButtonEl: HTMLButtonElement;
  private mentionSuggestState: MentionSuggestState | null = null;
  private isStreaming = false;

  constructor(leaf: WorkspaceLeaf, private readonly plugin: NovelForgePlugin) {
    super(leaf);
  }

  getViewType(): string {
    return VIEW_TYPE_NOVEL_FORGE_CHAT;
  }

  getDisplayText(): string {
    return "NovelForge";
  }

  getIcon(): string {
    return "bot";
  }

  async onOpen() {
    const { containerEl } = this;
    containerEl.empty();
    containerEl.addClass("novel-forge-chat-root");

    const headerEl = containerEl.createDiv({ cls: "novel-forge-shell-header" });
    const titleEl = headerEl.createDiv({ cls: "novel-forge-shell-title" });
    const logoEl = titleEl.createSpan({ cls: "novel-forge-shell-logo" });
    setIcon(logoEl, "bot");
    const titleTextEl = titleEl.createDiv();
    titleTextEl.createEl("h3", { text: "NovelForge" });
    titleTextEl.createDiv({ text: "Agent chat powered by the local server", cls: "novel-forge-shell-subtitle" });

    const headerActionsEl = headerEl.createDiv({ cls: "novel-forge-shell-actions" });
    new Setting(headerActionsEl)
      .addButton((button) =>
        button
          .setIcon("folder-plus")
          .setTooltip("初始化小说设定骨架")
          .onClick(() => {
            void this.plugin.initializeNovelProject();
          })
      )
      .addButton((button) =>
        button
          .setIcon("database")
          .setTooltip("同步 SQLite 索引")
          .onClick(() => {
            void this.plugin.syncSQLiteIndex();
          })
      )
      .addButton((button) =>
        button
          .setIcon("refresh-cw")
          .setTooltip("检查本地服务")
          .onClick(() => {
            void this.plugin.refreshHealth();
            new Notice("NovelForge: health check requested.");
          })
      )
      .addButton((button) =>
        button
          .setIcon("trash-2")
          .setTooltip("清空当前聊天")
          .onClick(() => {
            this.messages = [];
            this.conversationId = null;
            this.fileContextCache.clear();
            this.actionStates.clear();
            this.renderMessages();
            this.updateContextRow();
          })
      );

    const messagesWrapperEl = containerEl.createDiv({ cls: "novel-forge-messages-wrapper" });
    this.messagesEl = messagesWrapperEl.createDiv({ cls: "novel-forge-messages novel-forge-messages-focusable" });
    this.messagesEl.tabIndex = 0;

    const composerEl = containerEl.createDiv({ cls: "novel-forge-composer" });
    this.contextRowEl = composerEl.createDiv({ cls: "novel-forge-context-row" });
    this.updateContextRow();

    const inputWrapperEl = composerEl.createDiv({ cls: "novel-forge-input-wrapper" });
    this.mentionSuggestEl = inputWrapperEl.createDiv({ cls: "novel-forge-mention-suggest" });
    this.inputEl = inputWrapperEl.createEl("textarea", {
      attr: {
        placeholder: "让 Agent 续写、改稿、整理设定，输入 @ 引用文件...",
        rows: "3",
      },
    });

    this.inputEl.addEventListener("keydown", (event) => {
      if (this.handleMentionKeydown(event)) {
        return;
      }
      if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
        event.preventDefault();
        void this.sendMessage();
      }
    });
    this.inputEl.addEventListener("input", () => {
      this.autosizeInput();
      this.updateMentionSuggestions();
    });
    this.inputEl.addEventListener("click", () => {
      this.updateMentionSuggestions();
    });

    const toolbarEl = composerEl.createDiv({ cls: "novel-forge-input-toolbar" });
    toolbarEl.createDiv({ text: "Ctrl/⌘ Enter 发送", cls: "novel-forge-input-hint" });
    const sendButton = toolbarEl.createEl("button", { cls: "clickable-icon novel-forge-send-button" });
    setIcon(sendButton, "send");
    sendButton.setAttribute("aria-label", "发送");
    sendButton.addEventListener("click", () => {
      void this.sendMessage();
    });
    this.sendButtonEl = sendButton;

    this.renderMessages();
  }

  async sendMessage() {
    if (this.isStreaming) {
      new Notice("NovelForge: wait for the current response to finish.");
      return;
    }

    const text = this.inputEl.value.trim();
    if (!text) {
      return;
    }

    this.inputEl.value = "";
    this.autosizeInput();
    this.closeMentionSuggestions();

    const userMessage: ViewChatMessage = {
      id: randomId(),
      role: "user",
      content: text,
      timestamp: Date.now(),
    };
    const assistantMessage: ViewChatMessage = {
      id: randomId(),
      role: "assistant",
      content: "",
      timestamp: Date.now(),
      toolCalls: [],
      warnings: [],
      isPending: true,
    };
    this.messages.push(userMessage, assistantMessage);
    this.renderMessages();

    const startedAt = Date.now();
    this.setStreaming(true);

    try {
      const request = await this.buildAgentRequest();
      for await (const chunk of this.queryNovelForge(request)) {
        this.consumeChunk(assistantMessage, chunk);
      }
      assistantMessage.durationMs = Date.now() - startedAt;
    } catch (error) {
      assistantMessage.content = `请求失败：${error instanceof Error ? error.message : String(error)}`;
      assistantMessage.warnings = [assistantMessage.content];
    } finally {
      assistantMessage.isPending = false;
      this.setStreaming(false);
      this.renderMessages();
      this.updateContextRow();
    }
  }

  async beginProjectInitialization() {
    const summary = await runProjectInitialization(this.app);
    if (!summary) {
      return;
    }
    const details = [
      `创建 ${summary.applied} 项`,
      summary.skipped.length > 0 ? `跳过 ${summary.skipped.length} 项` : "",
      summary.failed > 0 ? `失败 ${summary.failed} 项` : "",
    ].filter(Boolean).join("，");
    const assistantMessage: ViewChatMessage = {
      id: randomId(),
      role: "assistant",
      content: `已为《${summary.projectName}》初始化小说设定骨架，目标目录：${getProjectRootLabel(summary.rootDir)}。${details}。`,
      timestamp: Date.now(),
      toolCalls: [],
      warnings: summary.failures.length > 0 ? summary.failures : [],
      traceId: null,
    };
    this.plugin.markDirtyPaths(summary.actions.map((action) => action.target_path));
    this.messages.push(assistantMessage);
    this.renderMessages();
    this.updateContextRow();
  }

  private async *queryNovelForge(request: Record<string, any>): AsyncGenerator<NovelForgeStreamChunk> {
    const api = new NovelForgeApi(this.plugin.settings);
    const response = await api.postJson("/agent/chat", request) as AgentChatResponse;
    this.conversationId = response.conversation_id;

    if (response.assistant_message) {
      yield { type: "text", content: response.assistant_message };
    }
    if (response.warnings.length > 0) {
      yield { type: "notice", level: "warning", content: response.warnings.join("; ") };
    }
    if (response.actions.length > 0) {
      yield { type: "tool_calls", toolCalls: response.actions.map(actionToToolCall) };
    }
    yield { type: "retrieval", retrievalContext: response.retrieval_context ?? null };
    yield { type: "usage", usage: response.token_usage };
    yield { type: "trace", traceId: response.trace_id };
    yield { type: "done" };
  }

  private consumeChunk(message: ViewChatMessage, chunk: NovelForgeStreamChunk) {
    if (chunk.type === "text") {
      message.content += chunk.content;
    } else if (chunk.type === "tool_calls") {
      message.toolCalls = [...(message.toolCalls ?? []), ...chunk.toolCalls];
    } else if (chunk.type === "notice") {
      const prefix = chunk.level === "warning" ? "Warning" : "Notice";
      message.warnings = [...(message.warnings ?? []), `${prefix}: ${chunk.content}`];
    } else if (chunk.type === "usage") {
      message.tokenUsage = chunk.usage;
    } else if (chunk.type === "retrieval") {
      message.retrievalContext = chunk.retrievalContext;
    } else if (chunk.type === "trace") {
      message.traceId = chunk.traceId;
    }
    this.renderMessages();
  }

  private async buildAgentRequest(): Promise<Record<string, any>> {
    const markdownView = this.app.workspace.getActiveViewOfType(MarkdownView);
    const editorFile = markdownView?.file ?? null;
    const file = editorFile ?? this.plugin.lastFocusedFile ?? this.app.workspace.getActiveFile();
    const editor = editorFile?.path === file?.path ? markdownView?.editor : undefined;
    const activeFileContent = await this.readActiveFileContent(file, editor);
    const currentFile = file?.path ?? null;
    const contextFiles: AgentContextFile[] = [];

    if (file) {
      await this.addContextFile(contextFiles, file, activeFileContent, "active", true);
    }

    const userMessages = this.messages.filter((message) => message.role === "user");
    const lastUserMessage = userMessages[userMessages.length - 1]?.content ?? "";
    const mentionedPaths = parseAtMentions(lastUserMessage);
    const missingMentions: string[] = [];
    for (const mention of mentionedPaths) {
      const mentionedFile = this.resolveMentionedFile(mention);
      if (!mentionedFile) {
        missingMentions.push(mention);
        continue;
      }
      if (mentionedFile.path === currentFile) {
        await this.addContextFile(contextFiles, mentionedFile, activeFileContent, "mention", true);
      } else {
        await this.addContextFile(contextFiles, mentionedFile, await this.app.vault.read(mentionedFile), "mention", true);
      }
    }

    if (missingMentions.length > 0) {
      new Notice(`NovelForge: 未找到 @ 文件：${missingMentions.join(", ")}`);
    }

    const knownContextFiles = Array.from(this.fileContextCache.values())
      .filter((knownFile) => !contextFiles.some((contextFile) => contextFile.path === knownFile.path));

    const apiMessages: ChatMessage[] = this.messages
      .filter((message) => message.role === "user" || (message.role === "assistant" && message.content.trim()))
      .map((message) => ({ role: message.role, content: message.content }));

    return {
      request_id: randomId(),
      conversation_id: this.conversationId,
      messages: apiMessages,
      current_file: currentFile,
      active_file_hash: file ? await sha256(activeFileContent) : null,
      context_files: contextFiles,
      known_context_files: knownContextFiles,
      selection: editor?.getSelection() ?? "",
      nearby_text: editor ? getNearbyText(editor, this.plugin.settings.nearbyLineRadius) : "",
      vault_files: this.app.vault.getFiles().map((vaultFile) => vaultFile.path),
      max_output_tokens: Math.max(this.plugin.settings.maxOutputTokens, 6000),
    };
  }

  private async readActiveFileContent(file: TFile | null, editor: Editor | undefined): Promise<string> {
    if (!file) {
      return "";
    }
    if (editor) {
      return editor.getValue();
    }
    return this.app.vault.read(file);
  }

  private async addContextFile(
    contextFiles: AgentContextFile[],
    file: TFile,
    content: string,
    reason: "active" | "mention",
    forceInclude: boolean
  ) {
    const contentHash = await sha256(content);
    const cached = this.fileContextCache.get(file.path);
    if (!forceInclude && cached?.content_hash === contentHash) {
      return;
    }

    const existing = contextFiles.find((contextFile) => contextFile.path === file.path);
    if (existing) {
      existing.content = content;
      existing.content_hash = contentHash;
      existing.reason = cached ? "changed" : reason;
    } else {
      contextFiles.push({
        path: file.path,
        content,
        content_hash: contentHash,
        reason: cached ? "changed" : reason,
      });
    }
    this.fileContextCache.set(file.path, {
      path: file.path,
      content_hash: contentHash,
    });
  }

  private resolveMentionedFile(mention: string): TFile | null {
    const normalized = mention.replace(/^\/+/, "");
    const candidates = [normalized];
    if (!normalized.endsWith(".md")) {
      candidates.push(`${normalized}.md`);
    }

    for (const candidate of candidates) {
      const exact = this.app.vault.getAbstractFileByPath(candidate);
      if (exact instanceof TFile) {
        return exact;
      }
    }

    const allFiles = this.app.vault.getFiles();
    const lowerCandidates = candidates.map((candidate) => candidate.toLowerCase());
    return allFiles.find((vaultFile) =>
      lowerCandidates.includes(vaultFile.path.toLowerCase())
      || lowerCandidates.includes(vaultFile.basename.toLowerCase())
      || lowerCandidates.includes(vaultFile.name.toLowerCase())
    ) ?? null;
  }

  private handleMentionKeydown(event: KeyboardEvent): boolean {
    if (!this.mentionSuggestState || this.mentionSuggestState.items.length === 0) {
      return false;
    }

    if (event.key === "ArrowDown") {
      event.preventDefault();
      this.mentionSuggestState.selectedIndex = (this.mentionSuggestState.selectedIndex + 1) % this.mentionSuggestState.items.length;
      this.renderMentionSuggestions();
      return true;
    }

    if (event.key === "ArrowUp") {
      event.preventDefault();
      this.mentionSuggestState.selectedIndex =
        (this.mentionSuggestState.selectedIndex - 1 + this.mentionSuggestState.items.length) % this.mentionSuggestState.items.length;
      this.renderMentionSuggestions();
      return true;
    }

    if (event.key === "Enter" || event.key === "Tab") {
      event.preventDefault();
      this.insertMentionSuggestion(this.mentionSuggestState.items[this.mentionSuggestState.selectedIndex]);
      return true;
    }

    if (event.key === "Escape") {
      event.preventDefault();
      this.closeMentionSuggestions();
      return true;
    }

    return false;
  }

  private updateMentionSuggestions() {
    const trigger = getMentionTrigger(this.inputEl.value, this.inputEl.selectionStart);
    if (!trigger) {
      this.closeMentionSuggestions();
      return;
    }

    const items = findMentionMatches(this.app.vault.getFiles(), trigger.query);
    if (items.length === 0) {
      this.closeMentionSuggestions();
      return;
    }

    this.mentionSuggestState = {
      ...trigger,
      items,
      selectedIndex: 0,
    };
    this.renderMentionSuggestions();
  }

  private renderMentionSuggestions() {
    if (!this.mentionSuggestState) {
      return;
    }

    this.mentionSuggestEl.empty();
    this.mentionSuggestEl.addClass("is-visible");
    this.mentionSuggestState.items.forEach((file, index) => {
      const itemEl = this.mentionSuggestEl.createDiv({
        cls: `novel-forge-mention-item${index === this.mentionSuggestState?.selectedIndex ? " is-selected" : ""}`,
      });
      const iconEl = itemEl.createSpan({ cls: "novel-forge-mention-icon" });
      setIcon(iconEl, file.extension === "md" ? "file-text" : "file");
      itemEl.createDiv({ text: file.path, cls: "novel-forge-mention-path" });
      itemEl.createDiv({ text: file.extension || "file", cls: "novel-forge-mention-ext" });
      itemEl.addEventListener("mousedown", (event) => {
        event.preventDefault();
        this.insertMentionSuggestion(file);
      });
    });
  }

  private closeMentionSuggestions() {
    this.mentionSuggestState = null;
    this.mentionSuggestEl?.removeClass("is-visible");
    this.mentionSuggestEl?.empty();
  }

  private insertMentionSuggestion(file: TFile) {
    if (!this.mentionSuggestState) {
      return;
    }
    const mentionText = formatMentionPath(file.path);
    const before = this.inputEl.value.slice(0, this.mentionSuggestState.start);
    const after = this.inputEl.value.slice(this.mentionSuggestState.end);
    const inserted = `${mentionText} `;
    this.inputEl.value = `${before}${inserted}${after}`;
    const cursor = before.length + inserted.length;
    this.inputEl.setSelectionRange(cursor, cursor);
    this.inputEl.focus();
    this.autosizeInput();
    this.closeMentionSuggestions();
  }

  private renderMessages() {
    this.messagesEl.empty();
    if (this.messages.length === 0) {
      const welcomeEl = this.messagesEl.createDiv({ cls: "novel-forge-welcome" });
      welcomeEl.createDiv({ text: "今天写哪一段？", cls: "novel-forge-welcome-greeting" });
      welcomeEl.createDiv({ text: "引用文件、提出修改意图，NovelForge 会先给出可授权的写入动作。", cls: "novel-forge-welcome-subtitle" });
      return;
    }

    for (const message of this.messages) {
      const messageEl = this.messagesEl.createDiv({
        cls: `novel-forge-message novel-forge-message-${message.role}`,
      });
      const roleEl = messageEl.createDiv({ cls: "novel-forge-message-role" });
      roleEl.createSpan({ text: message.role === "user" ? "你" : "NovelForge" });
      roleEl.createSpan({ text: formatTime(message.timestamp), cls: "novel-forge-message-time" });

      const contentEl = messageEl.createDiv({ cls: "novel-forge-message-content" });
      if (message.content) {
        renderPlainTextBlock(contentEl, message.content);
      } else if (message.isPending) {
        contentEl.createDiv({ text: "Thinking...", cls: "novel-forge-thinking" });
      }

      for (const warning of message.warnings ?? []) {
        const warningEl = contentEl.createDiv({ cls: "novel-forge-notice-block" });
        const iconEl = warningEl.createSpan();
        setIcon(iconEl, "alert-triangle");
        warningEl.createSpan({ text: warning });
      }

      for (const toolCall of message.toolCalls ?? []) {
        this.renderWriteToolBlock(contentEl, toolCall);
      }

      if (message.role === "assistant" && message.retrievalContext) {
        this.renderRetrievalDebugBlock(contentEl, message.retrievalContext);
      }

      if (message.role === "assistant" && (message.traceId || message.tokenUsage || message.durationMs !== undefined)) {
        this.renderAssistantFooter(contentEl, message);
      }
    }

    this.messagesEl.scrollTop = this.messagesEl.scrollHeight;
  }

  private renderRetrievalDebugBlock(containerEl: HTMLElement, retrieval: RetrieveContextResponse) {
    const detailsEl = containerEl.createEl("details", { cls: "novel-forge-rag-debug" });
    const summaryEl = detailsEl.createEl("summary", { cls: "novel-forge-rag-summary" });
    const iconEl = summaryEl.createSpan({ cls: "novel-forge-rag-icon" });
    setIcon(iconEl, "search");
    summaryEl.createSpan({
      text: `RAG ${retrieval.status}: ${retrieval.hits.length} hits, ${retrieval.planning_assets.length} assets`,
      cls: "novel-forge-rag-title",
    });

    if (retrieval.warnings.length > 0) {
      detailsEl.createDiv({ text: retrieval.warnings.join("; "), cls: "novel-forge-rag-warning" });
    }

    const assetRowEl = detailsEl.createDiv({ cls: "novel-forge-rag-assets" });
    for (const asset of retrieval.planning_assets.slice(0, 6)) {
      assetRowEl.createSpan({
        text: `${asset.asset_type}: ${asset.title}`,
        cls: "novel-forge-rag-pill",
      });
    }

    const hitsEl = detailsEl.createDiv({ cls: "novel-forge-rag-hits" });
    for (const hit of retrieval.hits.slice(0, 8)) {
      const hitEl = hitsEl.createDiv({ cls: "novel-forge-rag-hit" });
      const headEl = hitEl.createDiv({ cls: "novel-forge-rag-hit-head" });
      headEl.createSpan({ text: hit.file_path, cls: "novel-forge-rag-path" });
      headEl.createSpan({ text: hit.score.toFixed(3), cls: "novel-forge-rag-score" });
      hitEl.createDiv({ text: hit.sources.join(", "), cls: "novel-forge-rag-sources" });
      if (hit.reasons.length > 0) {
        hitEl.createDiv({ text: hit.reasons.slice(0, 4).join("; "), cls: "novel-forge-rag-reasons" });
      }
      hitEl.createDiv({ text: hit.snippet, cls: "novel-forge-rag-snippet" });
    }
  }

  private renderWriteToolBlock(containerEl: HTMLElement, toolCall: NovelForgeToolCall) {
    const risk = typeof toolCall.input.risk === "string" ? toolCall.input.risk : toolCall.sourceAction.risk;
    const blockEl = containerEl.createDiv({ cls: `novel-forge-write-edit-block risk-${risk}` });
    blockEl.dataset.toolId = toolCall.id;
    const headerEl = blockEl.createDiv({ cls: "novel-forge-write-edit-header" });
    headerEl.setAttribute("tabindex", "0");
    headerEl.setAttribute("role", "button");
    const iconEl = headerEl.createSpan({ cls: "novel-forge-write-edit-icon" });
    setIcon(iconEl, iconForTool(toolCall));
    headerEl.createSpan({ text: toolCall.name, cls: "novel-forge-write-edit-name" });
    headerEl.createSpan({ text: getToolSummary(toolCall), cls: "novel-forge-write-edit-summary" });
    headerEl.createSpan({ text: formatToolStats(toolCall), cls: "novel-forge-write-edit-stats" });
    headerEl.createSpan({ text: risk, cls: `novel-forge-risk novel-forge-risk-${risk}` });

    const pathEl = blockEl.createDiv({ cls: "novel-forge-action-path" });
    const pathIcon = pathEl.createSpan();
    setIcon(pathIcon, "file");
    pathEl.createSpan({ text: String(toolCall.input.file_path ?? toolCall.sourceAction.target_path) });

    const previewEl = blockEl.createDiv({ cls: "novel-forge-write-edit-diff" });
    renderToolDiff(previewEl, toolCall);

    const statusEl = blockEl.createDiv({ cls: "novel-forge-action-status" });
    const renderedState = this.actionStates.get(toolCall.id);
    if (renderedState) {
      statusEl.setText(renderedState.message);
      statusEl.toggleClass("is-error", renderedState.status === "failed");
      statusEl.toggleClass("is-success", renderedState.status === "applied");
      return;
    }

    const controlsEl = blockEl.createDiv({ cls: "novel-forge-action-controls" });
    const setting = new Setting(controlsEl)
      .addButton((button) =>
        button
          .setButtonText("拒绝")
          .onClick(() => {
            this.actionStates.set(toolCall.id, { status: "rejected", message: "已拒绝。" });
            this.renderMessages();
          })
      )
      .addButton((button) =>
        button
          .setCta()
          .setButtonText("允许一次并应用")
          .onClick(() => {
            void this.applyAuthorizedTool(toolCall, statusEl, setting);
          })
      )
      .addButton((button) =>
        button
          .setButtonText("本会话始终允许")
          .onClick(() => {
            this.plugin.sessionAuthorizations.add(authorizationKeyForAction(toolCall.sourceAction));
            void this.applyAuthorizedTool(toolCall, statusEl, setting);
          })
      );
  }

  private renderAssistantFooter(containerEl: HTMLElement, message: ViewChatMessage) {
    const footerEl = containerEl.createDiv({ cls: "novel-forge-response-footer" });
    if (message.durationMs !== undefined) {
      footerEl.createSpan({ text: `${Math.max(0.1, message.durationMs / 1000).toFixed(1)}s` });
    }
    if (message.tokenUsage?.total_tokens !== undefined) {
      footerEl.createSpan({ text: `${message.tokenUsage.total_tokens} tokens` });
    }
    if (message.traceId) {
      footerEl.createSpan({ text: `Trace ${message.traceId}` });
    }
  }

  private async applyAuthorizedTool(toolCall: NovelForgeToolCall, statusEl: HTMLElement, setting: Setting) {
    setting.setDisabled(true);
    this.actionStates.set(toolCall.id, { status: "applying", message: "正在应用..." });
    statusEl.setText("正在应用...");
    const result = await applyFileAction(this.app, toolCall.sourceAction);
    if (result.ok) {
      this.plugin.markDirtyPaths([toolCall.sourceAction.target_path]);
    }
    this.actionStates.set(toolCall.id, {
      status: result.ok ? "applied" : "failed",
      message: result.message,
    });
    this.renderMessages();
    new Notice(`NovelForge: ${result.message}`);
  }

  private updateContextRow() {
    if (!this.contextRowEl) {
      return;
    }
    this.contextRowEl.empty();
    const activeFile = this.plugin.lastFocusedFile ?? this.app.workspace.getActiveFile();
    this.renderContextChip(activeFile?.path ?? "No active file", activeFile ? "file-text" : "circle-off");
    this.renderContextChip(`${this.app.vault.getFiles().length} vault files`, "folder");
    if (this.conversationId) {
      this.renderContextChip(`session ${this.conversationId.slice(0, 8)}`, "messages-square");
    }
  }

  private renderContextChip(text: string, icon: string) {
    const chipEl = this.contextRowEl.createSpan({ cls: "novel-forge-context-chip" });
    const iconEl = chipEl.createSpan();
    setIcon(iconEl, icon);
    chipEl.createSpan({ text });
  }

  private setStreaming(streaming: boolean) {
    this.isStreaming = streaming;
    this.sendButtonEl?.toggleClass("is-disabled", streaming);
    this.inputEl?.toggleAttribute("disabled", streaming);
  }

  private autosizeInput() {
    this.inputEl.style.height = "auto";
    this.inputEl.style.height = `${Math.min(180, Math.max(72, this.inputEl.scrollHeight))}px`;
  }
}

function renderPlainTextBlock(containerEl: HTMLElement, text: string) {
  const blockEl = containerEl.createDiv({ cls: "novel-forge-text-block" });
  blockEl.setText(text);
}

function renderToolDiff(containerEl: HTMLElement, toolCall: NovelForgeToolCall) {
  const diffData = toolCall.diffData;
  if (!diffData || diffData.diffLines.length === 0) {
    containerEl.createDiv({ text: "No diff preview.", cls: "novel-forge-diff-no-changes" });
    return;
  }

  const displayCap = 80;
  for (const line of diffData.diffLines.slice(0, displayCap)) {
    const prefix = line.type === "insert" ? "+" : line.type === "delete" ? "-" : " ";
    renderDiffLine(containerEl, prefix, line.text || " ", line.type);
  }
  if (diffData.diffLines.length > displayCap) {
    containerEl.createDiv({
      text: `... ${diffData.diffLines.length - displayCap} more lines`,
      cls: "novel-forge-diff-separator",
    });
  }
}

function renderDiffLine(containerEl: HTMLElement, prefix: string, text: string, kind: "insert" | "delete" | "equal") {
  const lineEl = containerEl.createDiv({ cls: `novel-forge-diff-line novel-forge-diff-${kind}` });
  lineEl.createSpan({ text: prefix, cls: "novel-forge-diff-prefix" });
  lineEl.createSpan({ text, cls: "novel-forge-diff-text" });
}

function iconForTool(toolCall: NovelForgeToolCall): string {
  if (toolCall.name === "Write") {
    return "file-plus";
  }
  if (toolCall.name === "Edit" || toolCall.name === "apply_patch") {
    return "file-pen";
  }
  if (toolCall.name === "CreateFolder") {
    return "folder-plus";
  }
  return "trash-2";
}

function formatToolStats(toolCall: NovelForgeToolCall): string {
  const stats = toolCall.diffData?.stats ?? { added: 0, removed: 0 };
  if (stats.added === 0 && stats.removed === 0) {
    return "";
  }
  const added = stats.added > 0 ? `+${stats.added}` : "";
  const removed = stats.removed > 0 ? `-${stats.removed}` : "";
  return [added, removed].filter(Boolean).join(" ");
}

function formatTime(timestamp: number): string {
  return new Date(timestamp).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

function parseAtMentions(text: string): string[] {
  const mentions: string[] = [];
  const pattern = /(^|\s)@(?:<([^>]+)>|([^\s]+))/g;
  let match: RegExpExecArray | null;
  while ((match = pattern.exec(text)) !== null) {
    const mention = (match[2] ?? match[3])
      .trim()
      .replace(/[，。！？；：,.!?;:]+$/, "");
    if (mention) {
      mentions.push(mention);
    }
  }
  return Array.from(new Set(mentions));
}

function getMentionTrigger(text: string, cursor: number): Omit<MentionSuggestState, "items" | "selectedIndex"> | null {
  const beforeCursor = text.slice(0, cursor);
  const openAngleStart = beforeCursor.lastIndexOf("@<");
  if (openAngleStart >= 0) {
    const prefix = beforeCursor.slice(openAngleStart);
    const hasWhitespaceBefore = openAngleStart === 0 || /\s/.test(beforeCursor.charAt(openAngleStart - 1));
    if (hasWhitespaceBefore && !prefix.includes(">")) {
      return {
        start: openAngleStart,
        end: cursor,
        query: prefix.slice(2),
      };
    }
  }

  let start = cursor - 1;
  while (start >= 0 && !/\s/.test(text.charAt(start))) {
    start -= 1;
  }
  start += 1;

  if (text.charAt(start) !== "@") {
    return null;
  }

  return {
    start,
    end: cursor,
    query: text.slice(start + 1, cursor),
  };
}

function findMentionMatches(files: TFile[], query: string): TFile[] {
  const normalizedQuery = query.trim().toLowerCase();
  const scored = files
    .map((file) => ({ file, score: scoreMentionMatch(file, normalizedQuery) }))
    .filter((item) => item.score < Number.POSITIVE_INFINITY)
    .sort((left, right) => left.score - right.score || left.file.path.localeCompare(right.file.path));
  return scored.slice(0, 10).map((item) => item.file);
}

function scoreMentionMatch(file: TFile, query: string): number {
  if (!query) {
    return 100 + file.path.length;
  }

  const path = file.path.toLowerCase();
  const name = file.name.toLowerCase();
  const basename = file.basename.toLowerCase();

  if (path === query || name === query || basename === query) {
    return 0;
  }
  if (basename.startsWith(query)) {
    return 10 + basename.length;
  }
  if (name.startsWith(query)) {
    return 20 + name.length;
  }
  if (path.startsWith(query)) {
    return 30 + path.length;
  }
  if (basename.includes(query)) {
    return 40 + basename.indexOf(query);
  }
  if (name.includes(query)) {
    return 50 + name.indexOf(query);
  }
  if (path.includes(query)) {
    return 60 + path.indexOf(query);
  }
  return Number.POSITIVE_INFINITY;
}

function formatMentionPath(path: string): string {
  if (/\s/.test(path)) {
    return `@<${path}>`;
  }
  return `@${path}`;
}
