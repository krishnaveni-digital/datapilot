"""Reusable Streamlit renderers for an AnalysisRun.

Every renderer shows exactly what is stored on the run; when a section has no
data yet it shows an explanatory empty state rather than sample content.
Agent-/user-generated text is HTML-escaped before it touches unsafe_allow_html.
"""
from __future__ import annotations

import html
import json
from collections.abc import Callable
from pathlib import Path
from typing import Literal

import streamlit as st

from core.models import AnalysisRun
from core.output_manager import build_outputs_zip, chart_titles
from utils.security import redact_secrets, safe_markdown

StepState = Literal["pending", "active", "done", "warn", "failed", "skipped"]
STEPS = ("Ask", "Plan", "Code", "Run", "Self-correct", "Review", "Approve", "Answer")
AGENT_ICON = {"Planner": "🧭", "Coder": "💻", "Executor": "⚙️", "Reviewer": "🔍",
              "UserProxy": "👤", "System": "ℹ️"}
STATUS_LABEL = {
    "queued": "Queued - starting the agent team", "planning": "Planner is designing the analysis",
    "coding": "Coder is writing Python", "executing": "Executor is running code in the sandbox",
    "correcting": "Coder is fixing an execution error", "reviewing": "Reviewer is checking the results",
    "awaiting_approval": "Waiting for your approval", "approved": "Approved",
    "changes_requested": "Changes requested", "failed": "Failed", "stopped": "Stopped",
}


# ----------------------------------------------------------------------------- pure logic
def workflow_steps(run: AnalysisRun | None) -> list[tuple[str, StepState]]:
    """Derive each workflow step's state from what has actually happened in the run."""
    if run is None:
        return [(s, "pending") for s in STEPS]
    st_ = run.status
    any_ok = any(e.succeeded for e in run.executions)
    states: dict[str, StepState] = {s: "pending" for s in STEPS}
    states["Ask"] = "done"
    states["Plan"] = "done" if run.plan else ("active" if st_ == "planning" else "pending")
    states["Code"] = "done" if run.code_versions else ("active" if st_ == "coding" else "pending")
    if st_ == "executing":
        states["Run"] = "active"
    elif any_ok:
        states["Run"] = "done"
    elif run.executions:
        states["Run"] = "warn"

    if run.self_corrected:
        states["Self-correct"] = "done"
    elif st_ == "correcting" or (run.n_failed_executions and run.is_active):
        states["Self-correct"] = "active"
    elif any_ok and run.n_failed_executions == 0:
        states["Self-correct"] = "skipped"

    if run.reviewer_approved:
        states["Review"] = "done"
    elif st_ == "reviewing":
        states["Review"] = "active"
    elif run.reviews:
        states["Review"] = "warn"

    if run.human_decision == "approved":
        states["Approve"] = "done"
    elif st_ == "awaiting_approval":
        states["Approve"] = "active"
    elif run.human_decision == "changes_requested":
        states["Approve"] = "warn"

    if st_ == "approved" and run.final_answer:
        states["Answer"] = "done"

    if st_ in ("failed", "stopped"):
        for s in STEPS:
            if states[s] in ("pending", "active", "warn"):
                states[s] = "failed"
                break
    return [(s, states[s]) for s in STEPS]


# ----------------------------------------------------------------------------- renderers
def render_workflow(run: AnalysisRun | None) -> None:
    parts = []
    for i, (label, state) in enumerate(workflow_steps(run)):
        if i:
            parts.append('<span class="dp-arrow">›</span>')
        parts.append(f'<span class="dp-step {state}"><span class="dot"></span>{label}</span>')
    st.markdown(f'<div class="dp-steps">{"".join(parts)}</div>', unsafe_allow_html=True)
    if run is not None:
        label = STATUS_LABEL.get(run.status, run.status)
        if run.stop_reason:
            label += f" — {run.stop_reason}"
        st.caption(f"Status: **{safe_markdown(label)}**")


def render_activity(run: AnalysisRun) -> None:
    if not run.events:
        st.markdown('<div class="dp-empty">No agent activity yet.</div>', unsafe_allow_html=True)
        return
    items = []
    for ev in run.events:
        cls = "error" if ev.kind == "error" else ("review" if ev.kind == "review" else "")
        icon = AGENT_ICON.get(ev.agent, "•")
        t = ev.timestamp[11:19] if len(ev.timestamp) >= 19 else ev.timestamp
        items.append(f'<div class="dp-act {cls}">{icon} <b>{html.escape(ev.agent)}:</b> '
                     f'{html.escape(ev.summary)}<span class="t">{html.escape(t)}</span></div>')
    st.markdown(f'<div class="dp-activity">{"".join(items)}</div>', unsafe_allow_html=True)

    with st.expander("Full agent conversation log", expanded=False):
        for ev in run.events:
            if not ev.content:
                continue
            with st.chat_message(ev.agent, avatar=AGENT_ICON.get(ev.agent)):
                st.markdown(f"**{ev.agent}**")
                if ev.kind == "code":
                    st.code(ev.content, language="python")
                elif ev.kind in ("execution", "error"):
                    st.code(ev.content, language="text")
                else:
                    st.markdown(safe_markdown(ev.content))


def _empty(msg: str) -> None:
    st.markdown(f'<div class="dp-empty">{html.escape(msg)}</div>', unsafe_allow_html=True)


def render_plan(run: AnalysisRun) -> None:
    if run.plan:
        st.markdown(safe_markdown(run.plan))
    else:
        _empty("The Planner's step-by-step analysis plan will appear here.")


def render_code(run: AnalysisRun) -> None:
    if not run.code_versions:
        _empty("Python code generated by the Coder will appear here.")
        return
    n = len(run.code_versions)
    st.markdown(f"**Final script** (version {n} of {n})")
    st.code(run.latest_code, language="python", line_numbers=True)
    for i, code in enumerate(run.code_versions[:-1], start=1):
        with st.expander(f"Earlier version {i}"):
            st.code(code, language="python", line_numbers=True)


def render_execution(run: AnalysisRun) -> None:
    if not run.executions:
        _empty("Sandbox execution results, errors and corrections will appear here.")
        return
    if run.self_corrected:
        st.success(f"Self-correction worked: {run.n_failed_executions} failed attempt(s) were fixed "
                   "automatically by the Coder.")
    for ex in run.executions:
        if ex.timed_out:
            head, fn = f"Attempt {ex.attempt}: timed out after {ex.duration_s:.1f}s", st.error
        elif ex.succeeded:
            head, fn = f"Attempt {ex.attempt}: succeeded in {ex.duration_s:.1f}s", st.success
        else:
            head, fn = f"Attempt {ex.attempt}: failed (exit code {ex.exit_code})", st.error
        fn(head)
        with st.expander(f"Output of attempt {ex.attempt}", expanded=not ex.succeeded):
            if ex.stdout:
                st.code(ex.stdout, language="text")
            if ex.stderr:
                st.markdown("**Errors (stderr)**")
                st.code(ex.stderr, language="text")
            if not (ex.stdout or ex.stderr):
                _empty("No output was produced.")


def render_review(run: AnalysisRun) -> None:
    if not run.reviews:
        _empty("The Reviewer's verdict (APPROVED or FEEDBACK) will appear here.")
        return
    for i, r in enumerate(run.reviews, start=1):
        if r.approved:
            st.success(f"Review {i}: APPROVED")
        else:
            st.warning(f"Review {i}: FEEDBACK")
        if r.feedback:
            st.markdown(safe_markdown(r.feedback))


def render_answer(run: AnalysisRun, on_followup: Callable[[str], None] | None = None,
                  run_dir: Path | None = None) -> None:
    fa = run.final_answer
    if fa is None:
        if run.status == "failed":
            st.error(safe_markdown(redact_secrets(run.error)) or "The analysis could not be completed.")
        elif run.status == "stopped" and run.clarifications:
            questions = "\n".join(f"- {safe_markdown(q)}" for q in run.clarifications)
            st.info("**The Planner needs more information before it can answer reliably:**\n\n"
                    f"{questions}\n\nAnswer in the question box below (as a follow-up).")
        elif run.status == "stopped":
            st.warning(safe_markdown(run.stop_reason) or "The analysis stopped before an approved answer was produced.")
        else:
            _empty("The final answer appears here after the Reviewer approves the analysis.")
        return
    if not run.reviewer_approved:
        st.warning("These results have NOT been approved by the Reviewer.")
    if run.ungrounded_numbers:
        st.warning("Check before relying on these: the following numbers in the summary could not be traced to "
                   "the executed analysis output: " + ", ".join(run.ungrounded_numbers[:8]), icon="⚠️")
    st.markdown(f"### {safe_markdown(fa.direct_answer)}")
    if fa.metrics:
        cols = st.columns(min(len(fa.metrics), 4))
        for i, m in enumerate(fa.metrics):
            cols[i % len(cols)].metric(safe_markdown(m.get("label", "")), safe_markdown(m.get("value", "")),
                                       safe_markdown(m.get("delta")) or None)
    if fa.key_findings:
        st.markdown("#### Key findings")
        st.markdown("\n".join(f"- {safe_markdown(f)}" for f in fa.key_findings))
    if run.reproducibility:
        if run.reproducibility.get("identical"):
            st.success("Reproducible: " + run.reproducibility.get("detail", ""), icon="🔁")
        else:
            st.error("Reproducibility check failed: " + run.reproducibility.get("detail", ""), icon="⚠️")
    if run.charts:
        st.markdown("#### Charts")
        titles = chart_titles(run_dir) if run_dir is not None else {}
        chart_cols = st.columns(2)
        for i, path in enumerate(run.charts):
            if Path(path).exists():
                caption = titles.get(Path(path).name) or Path(path).stem.replace("_", " ").title()
                try:
                    chart_cols[i % 2].image(path, caption=caption)
                except Exception:  # one bad image must never break the whole results page
                    chart_cols[i % 2].caption(f"⚠️ Chart '{caption}' could not be displayed.")
    if fa.methodology:
        with st.expander("Where these numbers come from"):
            st.markdown(safe_markdown(fa.methodology))
    if fa.suggested_questions:
        st.markdown("#### Suggested next questions")
        for i, q in enumerate(fa.suggested_questions):
            if st.button(safe_markdown(q), key=f"sugg_{run.run_id}_{i}", disabled=on_followup is None):
                on_followup(q)


def render_approval(run: AnalysisRun,
                    on_decision: Callable[[AnalysisRun, str, str], None], can_decide: bool) -> None:
    """Approval controls. Shown only while the UserProxy is actually waiting for this run AND the
    Reviewer approved it - the agent workflow enforces the same rule server-side."""
    if run.status != "awaiting_approval" or not can_decide or not run.reviewer_approved:
        return
    with st.container(border=True):
        st.markdown("#### ✅ Your approval is needed")
        st.caption("The Reviewer agent approved this analysis. Confirm it, or tell the agents what to change - "
                   "they will revise it and ask you again.")
        feedback = st.text_area("What should be changed? (only needed when requesting changes)",
                                key=f"fb_{run.run_id}", height=80,
                                placeholder="e.g. Also break the decline down by region, in USD.")
        c1, c2, c3 = st.columns([2, 2, 1])
        if c1.button("Approve results", type="primary", key=f"approve_{run.run_id}", width="stretch"):
            on_decision(run, "approve", "")
            st.rerun()
        if c2.button("Request changes", key=f"changes_{run.run_id}", width="stretch",
                     disabled=not feedback.strip()):
            on_decision(run, "changes", feedback.strip())
            st.rerun()
        if c3.button("Discard", key=f"discard_{run.run_id}", width="stretch",
                     help="Stop without approving these results."):
            on_decision(run, "cancel", "")
            st.rerun()


def render_downloads(run: AnalysisRun, run_dir: Path) -> None:
    any_dl = False
    if run.script_path and Path(run.script_path).exists():
        st.download_button("⬇️ All outputs (.zip)", build_outputs_zip(run_dir),
                           file_name=f"datapilot_{run.run_id}.zip", mime="application/zip",
                           key=f"dl_zip_{run.run_id}", type="primary",
                           help="analysis.py, charts, results.json, PDF report (once approved) and the agent log.")
    script = Path(run.script_path) if run.script_path else None
    if script is not None and script.exists():
        # The last version that actually EXECUTED SUCCESSFULLY (not merely the latest draft).
        st.download_button("⬇️ analysis.py", script.read_bytes(), file_name="analysis.py",
                           mime="text/x-python", key=f"dl_py_{run.run_id}")
        any_dl = True
    results = run_dir / "results.json"
    if results.exists():
        st.download_button("⬇️ results.json", results.read_bytes(), file_name="results.json",
                           mime="application/json", key=f"dl_res_{run.run_id}")
        any_dl = True
    report = run_dir / "reports" / "final_report.pdf"
    if report.exists():
        st.download_button("⬇️ final_report.pdf", report.read_bytes(), file_name="final_report.pdf",
                           mime="application/pdf", key=f"dl_pdf_{run.run_id}")
        any_dl = True
    for i, path in enumerate(run.charts):
        p = Path(path)
        if p.exists():
            st.download_button(f"⬇️ {p.name}", p.read_bytes(), file_name=p.name, mime="image/png",
                               key=f"dl_chart_{run.run_id}_{i}")
            any_dl = True
    if run.events:
        st.download_button("⬇️ agent_log_and_metadata.json",
                           json.dumps(run.to_dict(), indent=2, default=str),
                           file_name=f"datapilot_run_{run.run_id}.json", mime="application/json",
                           key=f"dl_meta_{run.run_id}")
        any_dl = True
    if not any_dl:
        _empty("Downloads (analysis.py, charts, PDF report, agent log) become available as the agents produce them.")


def render_run_panel(run: AnalysisRun, run_dir: Path,
                     on_decision: Callable[[AnalysisRun, str, str], None],
                     on_followup: Callable[[str], None] | None, *, can_decide: bool = False) -> None:
    render_workflow(run)
    render_approval(run, on_decision, can_decide)
    tabs = st.tabs(["📊 Answer", "🤖 Agent activity", "🧭 Plan", "💻 Code",
                    "⚙️ Execution", "🔍 Review", "⬇️ Downloads"])
    with tabs[0]:
        render_answer(run, on_followup, run_dir)
    with tabs[1]:
        render_activity(run)
    with tabs[2]:
        render_plan(run)
    with tabs[3]:
        render_code(run)
    with tabs[4]:
        render_execution(run)
    with tabs[5]:
        render_review(run)
    with tabs[6]:
        render_downloads(run, run_dir)
