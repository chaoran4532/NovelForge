import {
  App,
  Editor,
  Modal,
  Notice,
  Plugin,
  PluginSettingTab,
  Setting,
  FileView,
  TFile,
} from "obsidian";

import { NovelForgeApi } from "./api";
import { requestEditAuthorization } from "./authorization";
import { NovelForgeChatView, VIEW_TYPE_NOVEL_FORGE_CHAT } from "./chat-view";
import {
  AuthorizationDecision,
  DEFAULT_SETTINGS,
  GenerationResponse,
  NovelForgeSettings,
  Patch,
} from "./types";
import {
  applyUniqueTextReplacement,
  getNearbyText,
  normalizeRange,
  randomId,
  sha256,
} from "./utils";

export default class NovelForgePlugin extends Plugin {
  settings: NovelForgeSettings;
  statusBarEl: HTMLElement;
  sessionAuthorizations = new Set<string>();
  lastFocusedFile: TFile | null = null;

  async onload() {
    await this.loadSettings();

    this.statusBarEl = this.addStatusBarItem();
    this.statusBarEl.setText("NovelForge: checking...");
    this.addSettingTab(new NovelForgeSettingTab(this.app, this));
    this.rememberFocusedFile(this.app.workspace.getActiveFile());

    this.registerEvent(
      this.app.workspace.on("file-open", (file) => {
        this.rememberFocusedFile(file);
      })
    );

    this.registerEvent(
      this.app.workspace.on("active-leaf-change", (leaf) => {
        const view = leaf?.view;
        if (view instanceof FileView) {
          this.rememberFocusedFile(view.file);
        }
      })
    );

    this.registerView(
      VIEW_TYPE_NOVEL_FORGE_CHAT,
      (leaf) => new NovelForgeChatView(leaf, this)
    );

    this.addRibbonIcon("bot", "NovelForge Chat", () => {
      void this.activateChatView();
    });

    this.addCommand({
      id: "novel-forge-open-chat",
      name: "NovelForge: Open Agent Chat",
      callback: () => {
        void this.activateChatView();
      },
    });

    this.addCommand({
      id: "novel-forge-continue-writing",
      name: "NovelForge: Continue Writing",
      editorCallback: (editor) => {
        void this.runWritingCommand(editor, this.app.workspace.getActiveFile(), "continue");
      },
    });

    this.addCommand({
      id: "novel-forge-rewrite-selection",
      name: "NovelForge: Rewrite Selection",
      editorCallback: (editor) => {
        void this.runWritingCommand(editor, this.app.workspace.getActiveFile(), "rewrite");
      },
    });

    void this.refreshHealth();
  }

  async onunload() {
    this.app.workspace.detachLeavesOfType(VIEW_TYPE_NOVEL_FORGE_CHAT);
  }

  async activateChatView() {
    this.rememberFocusedFile(this.app.workspace.getActiveFile());
    let leaf = this.app.workspace.getLeavesOfType(VIEW_TYPE_NOVEL_FORGE_CHAT)[0];
    if (!leaf) {
      leaf = this.app.workspace.getRightLeaf(false) ?? this.app.workspace.getLeaf(true);
      await leaf.setViewState({ type: VIEW_TYPE_NOVEL_FORGE_CHAT, active: true });
    }
    this.app.workspace.revealLeaf(leaf);
  }

  async loadSettings() {
    this.settings = Object.assign({}, DEFAULT_SETTINGS, await this.loadData());
  }

  async saveSettings() {
    await this.saveData(this.settings);
  }

  async refreshHealth() {
    try {
      const response = await new NovelForgeApi(this.settings).getJson("/health");
      const keyState = response.has_openai_api_key ? "key ok" : "no key";
      this.statusBarEl.setText(`NovelForge: ${response.status} (${keyState})`);
    } catch (error) {
      this.statusBarEl.setText("NovelForge: offline");
    }
  }

  rememberFocusedFile(file: TFile | null) {
    if (file) {
      this.lastFocusedFile = file;
    }
  }

  async runWritingCommand(editor: Editor, file: TFile | null, mode: "continue" | "rewrite") {
    if (!file) {
      new Notice("NovelForge: no active markdown file.");
      return;
    }

    const selection = editor.getSelection();
    if (mode === "rewrite" && !selection.trim()) {
      new Notice("NovelForge: select text before rewriting.");
      return;
    }

    const prompt = await promptUser(
      this.app,
      mode === "continue" ? "Continue Writing" : "Rewrite Selection",
      mode === "continue"
        ? "Describe what should happen next, or leave blank for a natural continuation."
        : "Describe the rewrite style, or leave blank for polishing."
    );
    if (prompt === null) {
      return;
    }

    const request = await this.buildRequest(editor, file, mode, prompt);
    const endpoint = mode === "rewrite" ? "/rewrite" : "/generate";

    try {
      new Notice("NovelForge: generating...");
      const response = await new NovelForgeApi(this.settings).postJson(endpoint, request) as GenerationResponse;
      if (response.status === "error") {
        new Notice(`NovelForge error: ${response.warnings.join("; ") || "generation failed"}`);
        return;
      }
      if (!response.patch) {
        new Notice("NovelForge: server returned no patch.");
        return;
      }
      const patch = response.patch;
      const authorization = await this.authorizePatch(patch);
      if (authorization === "deny") {
        new Notice("NovelForge: edit was not applied.");
        return;
      }
      const applied = await this.applyPatchIfSafe(editor, patch);
      if (applied) {
        const action = patch.edit_kind === "add" ? "added" : "modified";
        new Notice(`NovelForge ${action}: ${patch.summary} Trace: ${response.trace_id}`);
      }
    } catch (error) {
      new Notice(`NovelForge request failed: ${error instanceof Error ? error.message : String(error)}`);
    }
  }

  async buildRequest(editor: Editor, file: TFile, mode: "continue" | "rewrite", userPrompt: string) {
    const cursor = editor.getCursor();
    const selection = editor.getSelection();
    const content = editor.getValue();
    const selectionRange = selection ? normalizeRange(editor.getCursor("from"), editor.getCursor("to")) : null;

    return {
      request_id: randomId(),
      current_file: file.path,
      cursor_position: { line: cursor.line, ch: cursor.ch },
      selection,
      nearby_text: getNearbyText(editor, this.settings.nearbyLineRadius),
      user_prompt: userPrompt,
      mode,
      write_policy: {
        allow_patch: true,
        allow_new_entity_proposal: false,
        allow_fact_update_proposal: false,
        link_density: "light",
      },
      base_content_hash: await sha256(content),
      selection_range: selectionRange,
      max_output_tokens: this.settings.maxOutputTokens,
    };
  }

  async authorizePatch(patch: Patch): Promise<AuthorizationDecision> {
    const key = authorizationKeyForPatch(patch);
    if (this.sessionAuthorizations.has(key)) {
      return "allow_session";
    }

    const decision = await requestEditAuthorization(this.app, patch, key);
    if (decision === "allow_session") {
      this.sessionAuthorizations.add(key);
    }
    return decision;
  }

  async applyPatchIfSafe(editor: Editor, patch: Patch): Promise<boolean> {
    if (!patch.auto_apply) {
      new Notice("NovelForge: server did not allow auto-apply for this edit.");
      return false;
    }

    const currentHash = await sha256(editor.getValue());
    if (currentHash !== patch.base_content_hash) {
      new Notice("NovelForge: file changed since generation. Patch was not applied.");
      return false;
    }

    if (patch.operations.length !== 1) {
      new Notice("NovelForge: only single-operation patches are supported in this command.");
      return false;
    }

    const operation = patch.operations[0];
    if (operation.type === "insert_text") {
      if (operation.line === undefined || operation.ch === undefined) {
        new Notice("NovelForge: invalid insert patch.");
        return false;
      }
      editor.replaceRange(operation.text, { line: operation.line, ch: operation.ch });
    } else if (operation.type === "replace_range") {
      if (!operation.start || !operation.end) {
        new Notice("NovelForge: invalid replace patch.");
        return false;
      }
      if (operation.old_text !== undefined) {
        const currentText = editor.getRange(operation.start, operation.end);
        if (currentText !== operation.old_text) {
          new Notice("NovelForge: selected text changed. Edit was not applied.");
          return false;
        }
      }
      editor.replaceRange(operation.text, operation.start, operation.end);
    } else {
      if (!operation.old_text) {
        new Notice("NovelForge: invalid unique-text edit.");
        return false;
      }
      const applied = applyUniqueTextReplacement(editor, operation.old_text, operation.new_text ?? operation.text);
      if (!applied) {
        new Notice("NovelForge: target text was not unique. Edit was not applied.");
        return false;
      }
    }

    if (patch.warnings.length > 0) {
      new Notice(`NovelForge warnings: ${patch.warnings.join("; ")}`);
    }
    return true;
  }
}

class NovelForgeSettingTab extends PluginSettingTab {
  constructor(app: App, private readonly plugin: NovelForgePlugin) {
    super(app, plugin);
  }

  display(): void {
    const { containerEl } = this;
    containerEl.empty();
    containerEl.createEl("h2", { text: "NovelForge" });

    new Setting(containerEl)
      .setName("Local server URL")
      .setDesc("FastAPI server address.")
      .addText((text) =>
        text
          .setPlaceholder("http://127.0.0.1:8765")
          .setValue(this.plugin.settings.serverUrl)
          .onChange(async (value) => {
            this.plugin.settings.serverUrl = value.trim() || DEFAULT_SETTINGS.serverUrl;
            await this.plugin.saveSettings();
          })
      );

    new Setting(containerEl)
      .setName("Server API key")
      .setDesc("Optional local server shared secret. This is not your OpenAI API key.")
      .addText((text) =>
        text
          .setPlaceholder("optional")
          .setValue(this.plugin.settings.serverApiKey)
          .onChange(async (value) => {
            this.plugin.settings.serverApiKey = value;
            await this.plugin.saveSettings();
          })
      );

    new Setting(containerEl)
      .setName("Model")
      .setDesc("The actual OpenAI model is configured on the server.")
      .addText((text) =>
        text
          .setDisabled(true)
          .setValue(this.plugin.settings.defaultModelNote)
      );

    new Setting(containerEl)
      .setName("Max output tokens")
      .setDesc("Passed to the local server for each generation or agent turn.")
      .addText((text) =>
        text
          .setValue(String(this.plugin.settings.maxOutputTokens))
          .onChange(async (value) => {
            const parsed = Number.parseInt(value, 10);
            if (Number.isFinite(parsed) && parsed > 0) {
              this.plugin.settings.maxOutputTokens = parsed;
              await this.plugin.saveSettings();
            }
          })
      );

    new Setting(containerEl)
      .setName("Nearby line radius")
      .setDesc("How many lines around the cursor are sent as local context.")
      .addText((text) =>
        text
          .setValue(String(this.plugin.settings.nearbyLineRadius))
          .onChange(async (value) => {
            const parsed = Number.parseInt(value, 10);
            if (Number.isFinite(parsed) && parsed >= 1) {
              this.plugin.settings.nearbyLineRadius = parsed;
              await this.plugin.saveSettings();
            }
          })
      );

    new Setting(containerEl)
      .setName("Health check")
      .setDesc("Ping the local FastAPI server.")
      .addButton((button) =>
        button
          .setButtonText("Check")
          .onClick(async () => {
            await this.plugin.refreshHealth();
            new Notice("NovelForge: health check complete.");
          })
      );
  }
}

class TextPromptModal extends Modal {
  private value = "";
  private resolved = false;

  constructor(
    app: App,
    title: string,
    private readonly subtitle: string,
    private readonly onSubmit: (value: string | null) => void
  ) {
    super(app);
    this.titleEl.setText(title);
  }

  onOpen() {
    const { contentEl } = this;
    contentEl.empty();
    contentEl.createEl("p", { text: this.subtitle });
    const input = contentEl.createEl("textarea");
    input.addClass("novel-forge-preview");
    input.focus();
    input.addEventListener("input", () => {
      this.value = input.value;
    });

    new Setting(contentEl)
      .addButton((button) =>
        button
          .setButtonText("Cancel")
          .onClick(() => {
            this.resolved = true;
            this.onSubmit(null);
            this.close();
          })
      )
      .addButton((button) =>
        button
          .setCta()
          .setButtonText("Send")
          .onClick(() => {
            this.resolved = true;
            this.onSubmit(this.value);
            this.close();
          })
      );
  }

  onClose() {
    if (!this.resolved) {
      this.onSubmit(null);
    }
  }
}

function promptUser(app: App, title: string, subtitle: string): Promise<string | null> {
  return new Promise((resolve) => {
    new TextPromptModal(app, title, subtitle, resolve).open();
  });
}

function authorizationKeyForPatch(patch: Patch): string {
  const operation = patch.operations[0];
  const operationType = operation?.type ?? "unknown";
  return `${patch.edit_kind}:${operationType}`;
}
