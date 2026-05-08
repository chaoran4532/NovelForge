import { ItemView, Notice, setIcon, Setting, WorkspaceLeaf } from "obsidian";

import type NovelForgePlugin from "./main";
import { NovelForgeApi } from "./api";
import { requestActionAuthorization } from "./authorization";
import { applyFileAction, authorizationKeyForAction } from "./file-ops";
import {
  AgentFileAction,
  ProposalDecisionResponse,
  ProposalListResponse,
  ProposalRecord,
} from "./types";
import { randomId } from "./utils";

export const VIEW_TYPE_NOVEL_FORGE_PROPOSALS = "novel-forge-proposals";

type ProposalViewState = "idle" | "loading" | "loaded" | "error";

export class NovelForgeProposalsView extends ItemView {
  private state: ProposalViewState = "idle";
  private proposals: ProposalRecord[] = [];
  private errorText = "";
  private listEl: HTMLElement;

  constructor(leaf: WorkspaceLeaf, private readonly plugin: NovelForgePlugin) {
    super(leaf);
  }

  getViewType(): string {
    return VIEW_TYPE_NOVEL_FORGE_PROPOSALS;
  }

  getDisplayText(): string {
    return "NovelForge Proposals";
  }

  getIcon(): string {
    return "list-checks";
  }

  async onOpen() {
    const { containerEl } = this;
    containerEl.empty();
    containerEl.addClass("novel-forge-proposals-root");

    const headerEl = containerEl.createDiv({ cls: "novel-forge-proposals-header" });
    const titleEl = headerEl.createDiv({ cls: "novel-forge-proposals-title" });
    const iconEl = titleEl.createSpan();
    setIcon(iconEl, "list-checks");
    titleEl.createEl("h3", { text: "Proposals" });
    new Setting(headerEl)
      .addButton((button) =>
        button
          .setIcon("refresh-cw")
          .setTooltip("刷新待确认 proposal")
          .onClick(() => {
            void this.loadProposals();
          })
      );

    this.listEl = containerEl.createDiv({ cls: "novel-forge-proposals-list" });
    await this.loadProposals();
  }

  async loadProposals() {
    this.state = "loading";
    this.errorText = "";
    this.render();
    try {
      const response = await new NovelForgeApi(this.plugin.settings).postJson("/proposals/list", {
        request_id: randomId(),
        status: "pending",
        limit: 100,
      }) as ProposalListResponse;
      this.proposals = response.proposals;
      this.state = "loaded";
    } catch (error) {
      this.state = "error";
      this.errorText = error instanceof Error ? error.message : String(error);
    }
    this.render();
  }

  private render() {
    if (!this.listEl) {
      return;
    }
    this.listEl.empty();
    if (this.state === "loading") {
      this.listEl.createDiv({ text: "Loading proposals...", cls: "novel-forge-proposals-empty" });
      return;
    }
    if (this.state === "error") {
      this.listEl.createDiv({
        text: `Proposal panel failed: ${this.errorText}`,
        cls: "novel-forge-proposals-empty is-error",
      });
      return;
    }
    if (this.proposals.length === 0) {
      this.listEl.createDiv({ text: "No pending proposals.", cls: "novel-forge-proposals-empty" });
      return;
    }
    for (const proposal of this.proposals) {
      this.renderProposal(this.listEl, proposal);
    }
  }

  private renderProposal(containerEl: HTMLElement, proposal: ProposalRecord) {
    const cardEl = containerEl.createDiv({ cls: `novel-forge-proposal-card risk-${proposal.risk_level}` });
    const headEl = cardEl.createDiv({ cls: "novel-forge-proposal-head" });
    headEl.createSpan({ text: `#${proposal.proposal_id}`, cls: "novel-forge-proposal-id" });
    headEl.createSpan({ text: proposal.proposal_type, cls: "novel-forge-proposal-type" });
    headEl.createSpan({ text: proposal.risk_level, cls: `novel-forge-risk novel-forge-risk-${proposal.risk_level}` });

    cardEl.createDiv({ text: proposal.summary, cls: "novel-forge-proposal-summary" });
    if (proposal.rationale) {
      cardEl.createDiv({ text: proposal.rationale, cls: "novel-forge-proposal-rationale" });
    }
    if (proposal.target_path) {
      cardEl.createDiv({ text: proposal.target_path, cls: "novel-forge-proposal-path" });
    }
    if (proposal.warnings.length > 0) {
      cardEl.createDiv({ text: proposal.warnings.join("; "), cls: "novel-forge-proposal-warning" });
    }
    if (proposal.accept_actions.length === 0) {
      cardEl.createDiv({ text: "无自动写入动作。", cls: "novel-forge-proposal-no-actions" });
    } else {
      const actionsEl = cardEl.createDiv({ cls: "novel-forge-proposal-actions-preview" });
      for (const action of proposal.accept_actions) {
        actionsEl.createDiv({
          text: `${action.type}: ${action.target_path}`,
          cls: "novel-forge-proposal-action-line",
        });
      }
    }

    new Setting(cardEl)
      .addButton((button) =>
        button
          .setButtonText("拒绝")
          .onClick(() => {
            void this.rejectProposal(proposal);
          })
      )
      .addButton((button) =>
        button
          .setCta()
          .setButtonText(proposal.accept_actions.length > 0 ? "授权并接受" : "标记接受")
          .onClick(() => {
            void this.acceptProposal(proposal);
          })
      );
  }

  private async acceptProposal(proposal: ProposalRecord) {
    try {
      await this.applyAcceptActions(proposal.accept_actions);
      const response = await new NovelForgeApi(this.plugin.settings).postJson("/proposals/accept", {
        request_id: randomId(),
        proposal_id: proposal.proposal_id,
      }) as ProposalDecisionResponse;
      if (response.status === "error") {
        new Notice(`NovelForge proposal accept failed: ${response.warnings.join("; ") || "unknown error"}`);
        return;
      }
      new Notice(`NovelForge proposal accepted: #${proposal.proposal_id}`);
      await this.loadProposals();
    } catch (error) {
      new Notice(`NovelForge proposal accept failed: ${error instanceof Error ? error.message : String(error)}`);
    }
  }

  private async rejectProposal(proposal: ProposalRecord) {
    try {
      const response = await new NovelForgeApi(this.plugin.settings).postJson("/proposals/reject", {
        request_id: randomId(),
        proposal_id: proposal.proposal_id,
      }) as ProposalDecisionResponse;
      if (response.status === "error") {
        new Notice(`NovelForge proposal reject failed: ${response.warnings.join("; ") || "unknown error"}`);
        return;
      }
      new Notice(`NovelForge proposal rejected: #${proposal.proposal_id}`);
      await this.loadProposals();
    } catch (error) {
      new Notice(`NovelForge proposal reject failed: ${error instanceof Error ? error.message : String(error)}`);
    }
  }

  private async applyAcceptActions(actions: AgentFileAction[]) {
    const appliedPaths: string[] = [];
    for (const action of actions) {
      const key = authorizationKeyForAction(action);
      if (!this.plugin.sessionAuthorizations.has(key)) {
        const decision = await requestActionAuthorization(this.app, action, key);
        if (decision === "deny") {
          throw new Error("Proposal accept action was denied.");
        }
        if (decision === "allow_session") {
          this.plugin.sessionAuthorizations.add(key);
        }
      }
      const result = await applyFileAction(this.app, action);
      if (!result.ok) {
        throw new Error(result.message);
      }
      appliedPaths.push(action.target_path);
    }
    this.plugin.markDirtyPaths(appliedPaths);
  }
}
