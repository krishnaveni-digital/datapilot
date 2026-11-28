"""Phase 10: the Streamlit app driving the real background runner + AutoGen engine.

The app, EngineRunner thread, AnalysisEngine, AutoGen team, UserProxyAgent and HumanGate are all
real. Only the LLM is a scripted ReplayChatCompletionClient and the sandbox writes canned outputs,
so these tests run offline. (Live LLM + Docker behaviour is covered in test_human_approval.py.)
"""
import threading
import time
from pathlib import Path

import pytest
from autogen_ext.models.replay import ReplayChatCompletionClient
from streamlit.testing.v1 import AppTest

import config
import core.engine_runner as engine_runner
from agents.user_proxy import HumanGate
from core.agent_workflow import AnalysisEngine
from core.engine_runner import EngineRunner, get_runner
from core.session_manager import RUNNER_KEY, STATE_KEY, get_session, reset_session
from tests.test_reviewer import APPROVE
from tests.test_workflow import BUGGY, FAIL, PLAN, REFERENCE, _py
from tests.test_workflow_review import EvidenceSandbox, FEEDBACK, PLAN_UPDATE

APP = str(Path(__file__).resolve().parents[1] / "app.py")
FOLLOW_PLAN = PLAN.replace("Compute revenue by category for Aug and Sep.", "Compute revenue by region.")


class FlakySandbox(EvidenceSandbox):
    """First job fails with a real-looking traceback, later jobs succeed (self-correction in the UI)."""

    def run(self, job):
        if not self.jobs:
            self.jobs.append(job)
            return FAIL
        return super().run(job)


@pytest.fixture
def app_env(tmp_path, monkeypatch):
    monkeypatch.setenv("OUTPUT_DIR", str(tmp_path))
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-a-real-key-0000000000")
    monkeypatch.chdir(tmp_path)
    config.get_settings.cache_clear()
    script: dict = {"replies": [], "sandbox": EvidenceSandbox()}

    def fake_build_engine(session, settings, gate):
        return AnalysisEngine(session, settings=settings, gate=gate,
                              model_client=ReplayChatCompletionClient(script["replies"]),
                              sandbox=script["sandbox"])
    monkeypatch.setattr(engine_runner, "build_engine", fake_build_engine)
    yield script
    config.get_settings.cache_clear()


def _start(script, replies, sandbox=None) -> AppTest:
    script["replies"][:] = replies
    if sandbox is not None:
        script["sandbox"] = sandbox
    at = AppTest.from_file(APP, default_timeout=30)
    at.run()
    at.button(key="use_sample").click().run()
    assert not at.exception, at.exception
    return at


def _ask(at: AppTest, question: str) -> AppTest:
    # In a browser the live fragment reruns the page when the agents finish; AppTest does not run
    # timer-driven fragments, so refresh once to render the re-enabled question box before typing.
    at.run()
    at.text_area[0].input(question)
    next(b for b in at.button if "Analyze" in b.label).click()
    at.run()
    assert not at.exception, at.exception
    return at


def _wait(at: AppTest, cond, timeout=30.0) -> AppTest:
    end = time.time() + timeout
    while time.time() < end:
        at.run()
        assert not at.exception, at.exception
        if cond(at):
            # The background job may have changed state *after* that render (e.g. it finished just after
            # the page was drawn). Render once more so the page reflects the state the condition saw.
            at.run()
            assert not at.exception, at.exception
            if cond(at):
                return at
        time.sleep(0.05)
    raise AssertionError("condition not reached; current run status: "
                         f"{at.session_state[STATE_KEY].current_run.status}")


def _session(at):
    return at.session_state[STATE_KEY]


def _runner(at) -> EngineRunner:
    return at.session_state[RUNNER_KEY]


def _md(at) -> str:
    return " ".join(m.value for m in at.markdown)


def _waiting(at):
    return _runner(at).waiting_for_human and any("approval is needed" in m.value for m in at.markdown)


@pytest.fixture(autouse=True)
def _no_thread_leaks():
    before = {t.name for t in threading.enumerate()}
    yield
    time.sleep(0.05)
    leaked = [t.name for t in threading.enumerate()
              if t.name.startswith("datapilot-engine-") and t.name not in before]
    assert not leaked, f"engine threads left running: {leaked}"


def _cleanup(at):
    if RUNNER_KEY in at.session_state:
        _runner(at).shutdown()


# ============================================================================= full flow through the UI
def test_question_runs_in_background_and_human_approves(app_env):
    at = _start(app_env, [PLAN, _py(REFERENCE), APPROVE])
    try:
        _ask(at, "Why did revenue decline in September?")
        run = _session(at).current_run
        assert run.question == "Why did revenue decline in September?"
        # Inputs are locked while the agents work / wait for the human.
        assert next(b for b in at.button if "Analyze" in b.label).disabled
        _wait(at, _waiting)
        assert run.status == "awaiting_approval" and run.reviewer_approved
        assert "Revenue fell from $420,635.23" in _md(at)
        at.button(key=f"approve_{run.run_id}").click().run()
        _wait(at, lambda a: run.status == "approved" and not _runner(a).busy)
        assert run.human_decision == "approved"
        assert not next(b for b in at.button if "Analyze" in b.label).disabled   # follow-ups open again
        assert any(e.summary == "Human approved the analysis" for e in run.events)
    finally:
        _cleanup(at)


def test_request_changes_and_follow_up_through_ui(app_env):
    at = _start(app_env, [PLAN, _py(REFERENCE), APPROVE,
                          PLAN_UPDATE, _py(REFERENCE + "\n# regions", "added regional breakdown"), APPROVE,
                          FOLLOW_PLAN, _py(REFERENCE), APPROVE])
    try:
        _ask(at, "Why did revenue decline?")
        run1 = _session(at).current_run
        _wait(at, _waiting)
        assert at.button(key=f"changes_{run1.run_id}").disabled          # feedback required first
        at.text_area(key=f"fb_{run1.run_id}").input("Also break it down by region").run()
        at.button(key=f"changes_{run1.run_id}").click().run()
        _wait(at, lambda a: _waiting(a) and len(run1.reviews) == 2)
        assert run1.human_feedback == "Also break it down by region" and len(run1.code_versions) == 2
        at.button(key=f"approve_{run1.run_id}").click().run()
        _wait(at, lambda a: run1.status == "approved" and not _runner(a).busy)
        team = _runner(at)._engine.team

        _ask(at, "Which region sells the most?")                         # follow-up, same session
        run2 = _session(at).current_run
        assert run2 is not run1 and "Ask a follow-up question" in [t.label for t in at.text_area]
        _wait(at, _waiting)
        at.button(key=f"approve_{run2.run_id}").click().run()
        _wait(at, lambda a: run2.status == "approved" and not _runner(a).busy)
        assert _runner(at)._engine.team is team                           # same AutoGen team reused
        assert any(e.summary == "Follow-up question sent to the same agent team" for e in run2.events)
        assert "Previous questions" in _md(at)
        assert _session(at).team_state is not None                        # conversation state saved
        assert (_session(at).session_dir / "team_state.json").exists()
    finally:
        _cleanup(at)


def test_self_correction_visible_in_ui(app_env):
    at = _start(app_env, [PLAN, _py(BUGGY), _py(REFERENCE, "column is unit_price"), APPROVE],
                sandbox=FlakySandbox())
    try:
        _ask(at, "Why did revenue decline?")
        run = _session(at).current_run
        _wait(at, _waiting)
        assert run.self_corrected
        md = _md(at)
        assert "Corrected an execution error: column is unit_price" in md
        assert "Self-correction worked" in " ".join(s.value for s in at.success)
        at.button(key=f"discard_{run.run_id}").click().run()
        _wait(at, lambda a: not _runner(a).busy)
        assert run.status == "stopped" and run.human_decision is None
    finally:
        _cleanup(at)


def test_not_approved_result_offers_no_approval_controls(app_env):
    at = _start(app_env, [PLAN] + [_py(REFERENCE), FEEDBACK, PLAN_UPDATE] * 6)
    try:
        _ask(at, "Q?")
        run = _session(at).current_run
        _wait(at, lambda a: not _runner(a).busy, timeout=60)
        assert run.status == "stopped" and not run.reviewer_approved
        assert not any("approval is needed" in m.value for m in at.markdown)
        assert "NOT approved" in _md(at) or any("NOT approved" in w.value for w in at.warning)
    finally:
        _cleanup(at)


def test_demo_toggle_is_passed_to_the_engine(app_env):
    at = _start(app_env, [PLAN, _py(REFERENCE), APPROVE])
    try:
        at.toggle(key="demo_fault_injection").set_value(True).run()
        _ask(at, "Q?")
        run = _session(at).current_run
        _wait(at, _waiting)
        assert run.demo_fault_injection
        at.button(key=f"approve_{run.run_id}").click().run()
        _wait(at, lambda a: not _runner(a).busy)
    finally:
        _cleanup(at)


def test_reset_stops_background_thread_while_waiting(app_env):
    at = _start(app_env, [PLAN, _py(REFERENCE), APPROVE])
    _ask(at, "Q?")
    _wait(at, _waiting)
    runner = _runner(at)
    at.button(key="reset_session").click().run()
    assert not at.exception
    assert not runner.alive and not runner._thread.is_alive()
    assert RUNNER_KEY not in at.session_state and not _session(at).has_dataset


def test_dataset_locked_while_running(app_env):
    at = _start(app_env, [PLAN, _py(REFERENCE), APPROVE])
    try:
        _ask(at, "Q?")
        _wait(at, _waiting)
        assert at.sidebar.file_uploader[0].disabled
        assert any("cannot be changed" in c.value for c in at.sidebar.caption)
    finally:
        _cleanup(at)


# ============================================================================= runner unit tests
@pytest.fixture
def session(tmp_path, sample_csv_path):
    s = config.Settings(_env_file=None, output_dir=tmp_path, max_concurrent_analyses=1,
                        human_approval_timeout_s=60)
    sess = get_session({}, s)
    sess.load_dataset(sample_csv_path.read_bytes(), "sales_2026.csv")
    return sess


def test_runner_rejects_second_job_and_rebuilds_for_new_dataset(session, monkeypatch):
    def build(sess, settings, gate):
        return AnalysisEngine(sess, settings=settings, gate=gate, sandbox=EvidenceSandbox(),
                              model_client=ReplayChatCompletionClient([PLAN, _py(REFERENCE), APPROVE]))
    monkeypatch.setattr(engine_runner, "build_engine", build)
    state: dict = {}
    r = get_runner(state, session)
    r.submit(session.start_run("Q1"))
    with pytest.raises(RuntimeError, match="already running"):
        r.submit(session.start_run("Q2"))
    for _ in range(500):
        if r.waiting_for_human:
            break
        time.sleep(0.01)
    assert r.approve()
    r.wait(10)
    assert get_runner(state, session) is r                     # same dataset -> same runner
    session.load_dataset(b"units,unit_price,discount\n1,2,0\n", "other.csv")
    r2 = get_runner(state, session)
    assert r2 is not r and not r.alive                         # new dataset -> fresh engine/team
    reset_session(state, session.settings)
    assert not r2.alive


def test_human_approval_timeout_cancels(monkeypatch):
    import asyncio
    gate = HumanGate(timeout_s=0.05)
    assert asyncio.run(gate.input_func("?")) == "CANCEL"


def test_global_concurrency_limit(session, monkeypatch, tmp_path, sample_csv_path):
    """With MAX_CONCURRENT_ANALYSES=1, a second session's job waits until the first finishes."""
    def build(sess, settings, gate):
        return AnalysisEngine(sess, settings=settings, gate=gate, sandbox=EvidenceSandbox(),
                              model_client=ReplayChatCompletionClient([PLAN, _py(REFERENCE), APPROVE]))
    monkeypatch.setattr(engine_runner, "build_engine", build)
    other = get_session({}, session.settings)
    other.load_dataset(sample_csv_path.read_bytes(), "sales_2026.csv")
    r1, r2 = EngineRunner(session), EngineRunner(other)
    try:
        run1, run2 = session.start_run("A"), other.start_run("B")
        r1.submit(run1)
        for _ in range(500):
            if r1.waiting_for_human:
                break
            time.sleep(0.01)
        r2.submit(run2)
        time.sleep(0.3)
        assert run2.status == "queued" and any("free analysis slot" in e.summary for e in run2.events)
        r1.approve(); r1.wait(10)
        for _ in range(500):
            if r2.waiting_for_human:
                break
            time.sleep(0.01)
        assert run2.status == "awaiting_approval"
        r2.approve(); r2.wait(10)
    finally:
        r1.shutdown(); r2.shutdown()


# ============================================================================= live: real app + LLM + Docker
@pytest.mark.llm
@pytest.mark.docker
def test_live_app_end_to_end(tmp_path, monkeypatch, docker_sandbox_factory):
    """Nothing scripted: real Streamlit app, EngineRunner thread, OpenAI agents and Docker sandbox."""
    config.get_settings.cache_clear()
    if config.get_settings().openai_api_key is None:
        pytest.skip("OPENAI_API_KEY not configured")
    monkeypatch.setenv("OUTPUT_DIR", str(tmp_path))
    config.get_settings.cache_clear()
    at = AppTest.from_file(APP, default_timeout=60)
    at.run()
    at.button(key="use_sample").click().run()
    try:
        _ask(at, "Why did revenue decline in September compared to August?")
        run1 = _session(at).current_run
        _wait(at, lambda a: _waiting(a) or not _runner(a).busy, timeout=600)
        for e in run1.events:
            print(f"[run1][{e.agent}] {e.summary}")
        assert run1.status == "awaiting_approval", (run1.status, run1.stop_reason, run1.error)
        assert run1.final_answer.metrics and run1.charts and run1.script_path
        at.button(key=f"approve_{run1.run_id}").click().run()
        _wait(at, lambda a: run1.status == "approved" and not _runner(a).busy, timeout=30)

        _ask(at, "Which region had the highest revenue in October 2026, in USD?")
        run2 = _session(at).current_run
        _wait(at, lambda a: _waiting(a) or not _runner(a).busy, timeout=600)
        for e in run2.events:
            print(f"[run2][{e.agent}] {e.summary}")
        assert run2.status == "awaiting_approval", (run2.status, run2.stop_reason, run2.error)
        at.button(key=f"approve_{run2.run_id}").click().run()
        _wait(at, lambda a: run2.status == "approved" and not _runner(a).busy, timeout=30)
        print("run2:", run2.final_answer.direct_answer)
        assert run2.ungrounded_numbers == [] and run1.ungrounded_numbers == []
        assert not at.exception
    finally:
        _cleanup(at)
        config.get_settings.cache_clear()
