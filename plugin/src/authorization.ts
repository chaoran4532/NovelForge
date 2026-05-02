import { App, Modal, Setting } from "obsidian";

import { AgentFileAction, AuthorizationDecision, Patch } from "./types";

export function requestEditAuthorization(app: App, patch: Patch, key: string): Promise<AuthorizationDecision> {
  return new Promise((resolve) => {
    new EditAuthorizationModal(app, patch, key, resolve).open();
  });
}

export function requestActionAuthorization(
  app: App,
  action: AgentFileAction,
  key: string
): Promise<AuthorizationDecision> {
  return new Promise((resolve) => {
    new FileActionAuthorizationModal(app, action, key, resolve).open();
  });
}

class EditAuthorizationModal extends Modal {
  private resolved = false;

  constructor(
    app: App,
    private readonly patch: Patch,
    private readonly authorizationKey: string,
    private readonly onDecision: (decision: AuthorizationDecision) => void
  ) {
    super(app);
    this.titleEl.setText("Authorize NovelForge Edit");
  }

  onOpen() {
    const { contentEl } = this;
    contentEl.empty();

    contentEl.createEl("p", { text: this.patch.summary });
    contentEl.createEl("p", { text: `Operation: ${describePatch(this.patch)}` });
    contentEl.createEl("p", { text: `File: ${this.patch.target_file}` });
    contentEl.createEl("p", { text: `Session authorization key: ${this.authorizationKey}` });

    if (this.patch.warnings.length > 0) {
      contentEl.createEl("p", {
        text: `Warnings: ${this.patch.warnings.join("; ")}`,
        cls: "novel-forge-warning",
      });
    }

    const preview = contentEl.createEl("textarea");
    preview.addClass("novel-forge-preview");
    preview.value = previewPatchText(this.patch);
    preview.readOnly = true;

    addAuthorizationButtons(contentEl, (decision) => this.resolve(decision));
  }

  onClose() {
    if (!this.resolved) {
      this.onDecision("deny");
    }
  }

  private resolve(decision: AuthorizationDecision) {
    this.resolved = true;
    this.onDecision(decision);
    this.close();
  }
}

class FileActionAuthorizationModal extends Modal {
  private resolved = false;

  constructor(
    app: App,
    private readonly action: AgentFileAction,
    private readonly authorizationKey: string,
    private readonly onDecision: (decision: AuthorizationDecision) => void
  ) {
    super(app);
    this.titleEl.setText("Authorize File Action");
  }

  onOpen() {
    const { contentEl } = this;
    contentEl.empty();
    contentEl.createEl("p", { text: this.action.summary });
    contentEl.createEl("p", { text: `Action: ${describeAction(this.action)}` });
    contentEl.createEl("p", { text: `File: ${this.action.target_path}` });
    contentEl.createEl("p", { text: `Risk: ${this.action.risk}` });
    contentEl.createEl("p", { text: `Session authorization key: ${this.authorizationKey}` });

    const diff = contentEl.createDiv({ cls: "novel-forge-diff" });
    renderActionPreview(diff, this.action);

    addAuthorizationButtons(contentEl, (decision) => this.resolve(decision));
  }

  onClose() {
    if (!this.resolved) {
      this.onDecision("deny");
    }
  }

  private resolve(decision: AuthorizationDecision) {
    this.resolved = true;
    this.onDecision(decision);
    this.close();
  }
}

function addAuthorizationButtons(containerEl: HTMLElement, onDecision: (decision: AuthorizationDecision) => void) {
  new Setting(containerEl)
    .addButton((button) =>
      button
        .setButtonText("Deny")
        .onClick(() => {
          onDecision("deny");
        })
    )
    .addButton((button) =>
      button
        .setButtonText("Allow Once")
        .onClick(() => {
          onDecision("allow_once");
        })
    )
    .addButton((button) =>
      button
        .setCta()
        .setButtonText("Always Allow This Session")
        .onClick(() => {
          onDecision("allow_session");
        })
    );
}

function describePatch(patch: Patch): string {
  const operation = patch.operations[0];
  if (!operation) {
    return "unknown edit";
  }
  if (operation.type === "insert_text") {
    return "insert new text at the cursor";
  }
  if (operation.type === "replace_range") {
    return "replace the selected range";
  }
  return "replace one uniquely matched text span";
}

function previewPatchText(patch: Patch): string {
  const operation = patch.operations[0];
  if (!operation) {
    return "";
  }
  if (operation.type === "replace_range" || operation.type === "replace_unique_text") {
    return `Before:\n${operation.old_text ?? ""}\n\nAfter:\n${operation.new_text ?? operation.text}`;
  }
  return operation.new_text ?? operation.text;
}

function describeAction(action: AgentFileAction): string {
  if (action.type === "modify_file") {
    return "modify file";
  }
  if (action.type === "create_file") {
    return "create file";
  }
  if (action.type === "create_folder") {
    return "create folder";
  }
  return "delete file";
}

function renderActionPreview(containerEl: HTMLElement, action: AgentFileAction) {
  if (action.type === "modify_file") {
    renderLineDiff(containerEl, action.old_text ?? "", action.new_text ?? "");
    return;
  }
  if (action.type === "create_file") {
    containerEl.createEl("pre", {
      text: action.content ?? "",
      cls: "novel-forge-diff-added",
    });
    return;
  }
  if (action.type === "create_folder") {
    containerEl.createEl("div", { text: `+ ${action.target_path}`, cls: "novel-forge-diff-added" });
    return;
  }
  containerEl.createEl("div", { text: `- ${action.target_path}`, cls: "novel-forge-diff-removed" });
}

function renderLineDiff(containerEl: HTMLElement, before: string, after: string) {
  for (const line of before.split("\n")) {
    containerEl.createEl("div", { text: `- ${line}`, cls: "novel-forge-diff-removed" });
  }
  for (const line of after.split("\n")) {
    containerEl.createEl("div", { text: `+ ${line}`, cls: "novel-forge-diff-added" });
  }
}
