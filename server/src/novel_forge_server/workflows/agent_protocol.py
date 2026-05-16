from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from novel_forge_server.schemas import ProposalSuggestion


AgentRunStatus = Literal["success", "error", "partial_success"]
ReviewStatus = Literal["pass", "warning", "fail"]
CoordinatorDecisionKind = Literal["pass", "pass_with_warnings", "retry_once", "block"]
InternalRunStatus = Literal["success", "degraded_success", "partial_success", "blocked"]


@dataclass
class AgentSpec:
    name: str
    role: str
    system_prompt: str
    input_schema: dict[str, Any] = field(default_factory=dict)
    output_schema: dict[str, Any] = field(default_factory=dict)
    temperature: float = 0.1
    max_output_tokens: int = 1600
    required_evidence_sections: list[str] = field(default_factory=list)


@dataclass
class AgentRun:
    agent_name: str
    status: AgentRunStatus
    input_summary: str = ""
    output: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    token_usage: dict[str, Any] | None = None
    provider_result: dict[str, Any] | None = None

    def to_trace(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ReviewerFinding:
    severity: Literal["low", "medium", "high"] = "medium"
    category: str = "other"
    message: str = ""
    evidence_refs: list[str] = field(default_factory=list)
    suggested_fix: str = ""


@dataclass
class ReviewerReport:
    agent_name: str
    status: ReviewStatus
    summary: str = ""
    findings: list[ReviewerFinding] = field(default_factory=list)
    required_revisions: list[str] = field(default_factory=list)
    proposal_suggestions: list[ProposalSuggestion] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    confidence: float | None = None
    raw: dict[str, Any] | str | None = None
    agent_run: AgentRun | None = None

    def to_trace(self) -> dict[str, Any]:
        return {
            "agent_name": self.agent_name,
            "status": self.status,
            "summary": self.summary,
            "findings": [asdict(item) for item in self.findings],
            "required_revisions": self.required_revisions,
            "proposal_suggestions": [item.model_dump() for item in self.proposal_suggestions],
            "warnings": self.warnings,
            "confidence": self.confidence,
            "raw": self.raw,
            "agent_run": self.agent_run.to_trace() if self.agent_run else None,
        }


@dataclass
class RevisionBrief:
    retry_reason: str
    must_fix: list[str] = field(default_factory=list)
    must_preserve: list[str] = field(default_factory=list)
    do_not_change: list[str] = field(default_factory=list)
    evidence_refs: list[str] = field(default_factory=list)
    max_retry_count: int = 1

    def to_trace(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class CoordinatorDecision:
    decision: CoordinatorDecisionKind
    internal_status: InternalRunStatus
    action_allowed: bool
    summary: str = ""
    revision_brief: RevisionBrief | None = None
    warnings: list[str] = field(default_factory=list)
    proposal_suggestions: list[ProposalSuggestion] = field(default_factory=list)
    blocking_findings: list[ReviewerFinding] = field(default_factory=list)

    def to_trace(self) -> dict[str, Any]:
        return {
            "decision": self.decision,
            "internal_status": self.internal_status,
            "action_allowed": self.action_allowed,
            "summary": self.summary,
            "revision_brief": self.revision_brief.to_trace() if self.revision_brief else None,
            "warnings": self.warnings,
            "proposal_suggestions": [item.model_dump() for item in self.proposal_suggestions],
            "blocking_findings": [asdict(item) for item in self.blocking_findings],
        }
