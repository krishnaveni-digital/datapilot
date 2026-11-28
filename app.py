"""DataPilot – Self-Correcting Data Analyst (Streamlit entry point).

Run locally:  streamlit run app.py
This module only composes the UI; logic lives in core/, agents/ and ui/.
"""
from __future__ import annotations

import time

import pandas as pd
import streamlit as st

from config import get_settings
from core.data_profiler import suggest_questions
from core.models import AnalysisRun
from core.engine_runner import EngineRunner, get_runner
from core.session_manager import AppSession, cleanup_stale_sessions, get_session
from ui.components import render_run_panel
from ui.sidebar import DEMO_FAULT_KEY, render_sidebar
from ui.styles import CSS
from utils.logging_config import get_logger, setup_logging
from utils.security import RateLimiter, check_password, safe_markdown

st.set_page_config(page_title="DataPilot – Self-Correcting Data Analyst", page_icon="🧭",
                   layout="wide", initial_sidebar_state="expanded")

settings = get_settings()
setup_logging(settings.log_level)
log = get_logger("datapilot.app")


@st.cache_resource(show_spinner=False)
def _startup_housekeeping() -> int:
    """Runs once per server process."""
    return cleanup_stale_sessions(settings, max_age_hours=24)


_startup_housekeeping()
st.markdown(CSS, unsafe_allow_html=True)


# ----------------------------------------------------------------------------- actions
REFRESH_SECONDS = 1.5
_WAS_BUSY = "_dp_run_phase"   # last rendered phase: idle | working | waiting


def _runner(session: AppSession) -> EngineRunner:
    return get_runner(st.session_state, session)


_RATE_KEY = "_dp_rate_limiter"
_AUTH_KEY = "_dp_authenticated"
_AUTH_FAILS = "_dp_auth_failures"


def _rate_limiter() -> RateLimiter:
    if _RATE_KEY not in st.session_state:
        st.session_state[_RATE_KEY] = RateLimiter(settings.max_questions_per_hour, 3600)
    return st.session_state[_RATE_KEY]


def submit_question(session: AppSession, question: str) -> None:
    """Record the question and hand it to the session's background agent runner."""
    if settings.openai_api_key is None:
        st.warning("Configure your OpenAI API key first (secrets/openai_api_key.txt or .env).")
        return
    runner = _runner(session)
    if runner.busy:
        st.warning("Please finish the current analysis first (approve it, request changes or discard it).")
        return
    limiter = _rate_limiter()
    if not limiter.allow():
        st.warning(f"You have reached the limit of {settings.max_questions_per_hour} questions per hour. "
                   f"Please try again in about {max(1, limiter.retry_after_s() // 60)} minute(s).")
        return
    try:
        run = session.start_run(question)
    except (ValueError, RuntimeError) as exc:
        st.warning(str(exc))
        return
    run.add_event("UserProxy", "Question submitted", content=run.question)
    runner.submit(run, demo_fault_injection=bool(st.session_state.get(DEMO_FAULT_KEY, False)))
    st.rerun()


def record_decision(run: AnalysisRun, decision: str, feedback: str) -> None:
    """Human decision -> HumanGate -> UserProxyAgent inside the running agent team.

    The UI never changes the run's status itself; the workflow does, and only accepts an
    approval while the Reviewer-approved run is actually waiting for the human."""
    session = get_session(st.session_state, settings)
    runner = _runner(session)
    if decision == "approve":
        ok = runner.approve()
    elif decision == "changes":
        ok = runner.request_changes(feedback)
    else:
        ok = runner.cancel_review()
    if not ok:
        st.warning("This analysis is no longer waiting for a decision.")


# ----------------------------------------------------------------------------- page sections
def render_welcome() -> None:
    st.markdown('<div class="dp-section">How it works</div>', unsafe_allow_html=True)
    steps = [
        ("01", "Upload", "Add a sales CSV in the sidebar, or start with the sample dataset."),
        ("02", "Ask", "Ask a business question in plain English. No Python or SQL needed."),
        ("03", "Agents work", "AI agents plan the analysis, write and run the code, fix their own errors and check the results."),
        ("04", "You approve", "Review the answer, charts and code. Approve it, or ask for changes."),
    ]
    cols = st.columns(4)
    for col, (num, title, text) in zip(cols, steps):
        col.markdown(f'<div class="dp-card dp-step-card"><div class="dp-num">{num}</div><h4>{title}</h4>'
                     f'<p>{text}</p></div>', unsafe_allow_html=True)

    st.markdown('<div class="dp-section">Your analyst team</div>', unsafe_allow_html=True)
    agents = [
        ("Strategy", "Planner", "Reads your data's structure and designs a step-by-step analysis plan."),
        ("Engineering", "Coder", "Writes pandas and matplotlib code, and fixes it when it fails."),
        ("Execution", "Executor", "Runs the code in an isolated, offline Docker sandbox."),
        ("Quality", "Reviewer", "Checks the numbers, labels and conclusions, then approves or sends feedback."),
        ("Decision", "You", "As the UserProxy, you give the final approval and ask follow-up questions."),
    ]
    cols = st.columns(5)
    for col, (role, title, text) in zip(cols, agents):
        col.markdown(f'<div class="dp-card dp-agent-card"><div class="dp-role">{role}</div><h4>{title}</h4>'
                     f'<p>{text}</p></div>', unsafe_allow_html=True)


def _short_range(start: str, end: str) -> str:
    """'2026-01-01' .. '2026-10-31' -> 'Jan – Oct 2026' (fits a metric tile)."""
    try:
        a, b = pd.Timestamp(start), pd.Timestamp(end)
    except (ValueError, TypeError):
        return f"{start} → {end}"
    if a.year == b.year:
        return f"{a:%b} – {b:%b %Y}" if a.month != b.month else f"{b:%b %Y}"
    return f"{a:%b %Y} – {b:%b %Y}"


def _months_covered(start: str, end: str) -> str:
    try:
        a, b = pd.Timestamp(start), pd.Timestamp(end)
    except (ValueError, TypeError):
        return "—"
    return str((b.year - a.year) * 12 + b.month - a.month + 1)


def render_dataset_glance(session: AppSession) -> None:
    prof = session.profile
    dates = [c for c in prof.columns if c.role == "datetime"]
    s = prof.sales_schema
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Rows", f"{prof.n_rows:,}")
    c2.metric("Columns", prof.n_cols)
    c3.metric("Months covered", _months_covered(dates[0].min, dates[0].max) if dates else "—")
    c4.metric("Revenue", "Ready" if s and s.revenue_computable else "Needs input")
    if dates:
        st.caption(f"Data from **{_short_range(dates[0].min, dates[0].max)}** "
                   f"({dates[0].min} → {dates[0].max}, column `{dates[0].name}`)")
    if s and s.clarification_needed:
        for q in s.clarification_needed:
            st.warning(f"**Clarification needed:** {q}")


def render_question_box(session: AppSession, busy: bool) -> None:
    is_followup = bool(session.runs)
    no_key = settings.openai_api_key is None
    with st.form("ask_form", clear_on_submit=True, border=True):
        q = st.text_area(
            "Ask a follow-up question" if is_followup else "Ask a business question",
            placeholder="e.g. Why did revenue decline last month, and which region and products drove it?",
            height=90, max_chars=1000, disabled=busy or no_key,
        )
        submitted = st.form_submit_button("Analyze", type="primary", disabled=busy or no_key)
    if busy:
        st.caption("⏳ The agents are working on your question. Follow-up questions open once you approve, "
                   "request changes or discard the current result.")
    if submitted:
        submit_question(session, q)

    if not is_followup:
        ideas = suggest_questions(session.profile)
        if ideas:
            st.caption("Suggested questions for this dataset:")
            for i, idea in enumerate(ideas):
                if st.button(idea, key=f"idea_{i}", disabled=busy or no_key):
                    submit_question(session, idea)


def render_history(session: AppSession) -> None:
    for run in session.runs[:-1][::-1]:
        label = run.final_answer.direct_answer if run.final_answer else run.status
        with st.expander(f"Earlier: {run.question[:90]}  ·  {label[:60]}"):
            render_run_panel(run, session.run_dir(run), record_decision, None)


# ----------------------------------------------------------------------------- live run panel
def _live_run_panel() -> None:
    """Re-rendered every REFRESH_SECONDS while the agents work (st.fragment), so progress is live
    without re-running the whole page. When the job finishes, one full rerun re-enables the inputs."""
    session = get_session(st.session_state, settings)
    run = session.current_run
    if run is None:
        return
    runner = _runner(session)
    busy = runner.busy
    with st.chat_message("user", avatar="💬"):
        st.markdown(f"**{safe_markdown(run.question)}**")
    if busy and not runner.waiting_for_human:
        st.caption("🔄 Live - updating automatically while the agents work.")
    render_run_panel(run, session.run_dir(run), record_decision,
                     None if busy else (lambda q: submit_question(session, q)),
                     can_decide=runner.waiting_for_human)
    # Auto-refresh only while the agents work - never while the user is typing feedback. Any change of
    # phase (working -> waiting for you -> finished) triggers one full rerun so refresh/inputs follow it.
    phase = _phase(runner)
    previous = st.session_state.get(_WAS_BUSY)
    st.session_state[_WAS_BUSY] = phase
    if previous is not None and previous != phase:
        st.rerun()


def _phase(runner: EngineRunner | None) -> str:
    if runner is None or not runner.busy:
        return "idle"
    return "waiting" if runner.waiting_for_human else "working"


# ----------------------------------------------------------------------------- main
def require_login() -> bool:
    """Optional password gate (APP_PASSWORD). Returns True when the visitor may use the app."""
    if settings.app_password is None or st.session_state.get(_AUTH_KEY):
        return True
    st.markdown('<div class="dp-hero"><div class="dp-eyebrow">DataPilot · Self-Correcting Data Analyst</div>'
                '<h1>Welcome back.</h1><p>Please sign in to continue.</p></div><hr class="dp-rule">',
                unsafe_allow_html=True)
    fails = st.session_state.get(_AUTH_FAILS, 0)
    with st.form("login_form"):
        pw = st.text_input("Password", type="password", key="login_password")
        ok = st.form_submit_button("Sign in", type="primary", disabled=fails >= 10)
    if fails >= 10:
        st.error("Too many failed attempts. Close this tab and try again later.")
    elif ok:
        if check_password(pw, settings.app_password.get_secret_value()):
            st.session_state[_AUTH_KEY] = True
            st.session_state.pop(_AUTH_FAILS, None)
            st.rerun()
        st.session_state[_AUTH_FAILS] = fails + 1
        time.sleep(min(2 ** fails, 8))   # slows down password guessing
        st.error("Incorrect password.")
    return False


def main() -> None:
    if not require_login():
        return
    session = get_session(st.session_state, settings)
    runner = _runner(session) if session.has_dataset else None
    busy = bool(runner and runner.busy)
    render_sidebar(session, busy=busy)

    st.markdown('<div class="dp-hero"><div class="dp-eyebrow">DataPilot · Self-Correcting Data Analyst</div>'
                '<h1>Answers you can trust, from your own data.</h1>'
                '<p>Ask a business question in plain English. A team of AI agents plans the analysis, '
                'writes and runs the code, fixes its own mistakes and checks every number before '
                'you approve the result.</p></div><hr class="dp-rule">', unsafe_allow_html=True)

    if settings.openai_api_key is None:
        st.warning("The OpenAI API key is not configured. Paste it into `secrets/openai_api_key.txt` "
                   "(or set `OPENAI_API_KEY` in `.env`) to enable the AI agents.", icon="🔑")

    if not session.has_dataset:
        render_welcome()
        return

    render_dataset_glance(session)
    render_question_box(session, busy)

    if session.current_run is not None:
        st.divider()
        st.session_state[_WAS_BUSY] = _phase(runner)
        st.fragment(_live_run_panel, run_every=REFRESH_SECONDS if _phase(runner) == "working" else None)()
        if len(session.runs) > 1:
            st.markdown("#### Previous questions")
            render_history(session)


main()
