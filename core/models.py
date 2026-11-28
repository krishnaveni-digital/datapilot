"""Data model for one analysis run.

The agent workflow (Phases 4-10) writes into these records; the UI only ever
renders what is actually stored here - there is no canned/sample output.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Literal

from utils.helpers import new_session_id, utc_now_iso

AgentName = Literal["UserProxy", "Planner", "Coder", "Executor", "Reviewer", "System"]
RunStatus = Literal[
    "queued", "planning", "coding", "executing", "correcting", "reviewing",
    "awaiting_approval", "approved", "changes_requested", "failed", "stopped",
]
ACTIVE_STATUSES = {"queued", "planning", "coding", "executing", "correcting", "reviewing"}
TERMINAL_STATUSES = {"approved", "failed", "stopped"}


@dataclass
class AgentEvent:
    agent: AgentName
    summary: str                 # one-line, user-facing ("Analysis plan created")
    content: str = ""            # full message text (shown in the conversation log)
    kind: str = "message"        # message | code | execution | review | error | approval
    timestamp: str = field(default_factory=utc_now_iso)


@dataclass
class ExecutionRecord:
    attempt: int
    exit_code: int
    stdout: str
    stderr: str
    duration_s: float
    timed_out: bool = False
    artifacts: list[str] = field(default_factory=list)  # absolute paths of accepted charts
    kind: Literal["sandbox", "validation", "contract"] = "sandbox"  # what failed (if it failed)
    code: str = ""

    @property
    def succeeded(self) -> bool:
        return self.exit_code == 0 and not self.timed_out


@dataclass
class ReviewRecord:
    approved: bool
    feedback: str
    timestamp: str = field(default_factory=utc_now_iso)


@dataclass
class FinalAnswer:
    direct_answer: str
    key_findings: list[str] = field(default_factory=list)
    metrics: list[dict] = field(default_factory=list)   # {"label","value","delta"}
    methodology: str = ""
    suggested_questions: list[str] = field(default_factory=list)


@dataclass
class AnalysisRun:
    question: str
    run_id: str = field(default_factory=new_session_id)
    created_at: str = field(default_factory=utc_now_iso)
    status: RunStatus = "queued"
    events: list[AgentEvent] = field(default_factory=list)
    plan: str | None = None
    code_versions: list[str] = field(default_factory=list)
    executions: list[ExecutionRecord] = field(default_factory=list)
    reviews: list[ReviewRecord] = field(default_factory=list)
    final_answer: FinalAnswer | None = None
    charts: list[str] = field(default_factory=list)      # absolute PNG paths
    human_decision: Literal["approved", "changes_requested"] | None = None
    human_feedback: str | None = None
    error: str | None = None
    stop_reason: str | None = None
    clarifications: list[str] = field(default_factory=list)
    demo_fault_injection: bool = False
    messages_used: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    script_path: str | None = None   # final working analysis.py on disk
    ungrounded_numbers: list[str] = field(default_factory=list)  # answer numbers not found in the output
    reproducibility: dict | None = None   # result of re-running analysis.py in a fresh sandbox
    report_path: str | None = None        # reports/final_report.pdf after approval

    # Derived views used by the UI ----------------------------------------
    @property
    def is_active(self) -> bool:
        return self.status in ACTIVE_STATUSES

    @property
    def n_failed_executions(self) -> int:
        return sum(1 for e in self.executions if not e.succeeded)

    @property
    def self_corrected(self) -> bool:
        """True only if a failed execution was later followed by a successful one."""
        seen_fail = False
        for e in self.executions:
            if not e.succeeded:
                seen_fail = True
            elif seen_fail:
                return True
        return False

    @property
    def reviewer_approved(self) -> bool:
        return bool(self.reviews) and self.reviews[-1].approved

    @property
    def latest_code(self) -> str | None:
        return self.code_versions[-1] if self.code_versions else None

    def add_event(self, agent: AgentName, summary: str, content: str = "", kind: str = "message") -> None:
        self.events.append(AgentEvent(agent=agent, summary=summary, content=content, kind=kind))

    def to_dict(self) -> dict:
        return asdict(self)
