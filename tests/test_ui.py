"""Phase 3: Streamlit UI (via streamlit.testing.AppTest), session manager and workflow-step logic."""
import os
import time
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

import config
from config import Settings
from core.models import AnalysisRun, ExecutionRecord, ReviewRecord
from core.session_manager import STATE_KEY, cleanup_stale_sessions, get_session, reset_session
from ui.components import workflow_steps

ROOT = Path(__file__).resolve().parents[1]
APP = str(ROOT / "app.py")


@pytest.fixture
def isolated_outputs(tmp_path, monkeypatch):
    """Point OUTPUT_DIR at a temp dir and ensure no real API key leaks into tests."""
    monkeypatch.setenv("OUTPUT_DIR", str(tmp_path))
    monkeypatch.setenv("OPENAI_API_KEY", "")
    monkeypatch.chdir(tmp_path)  # so a developer's real .env is not auto-loaded via CWD
    config.get_settings.cache_clear()
    yield tmp_path
    config.get_settings.cache_clear()


def _app() -> AppTest:
    at = AppTest.from_file(APP, default_timeout=30)
    at.run()
    assert not at.exception, at.exception
    return at


def _click(at: AppTest, key: str) -> AppTest:
    at.button(key=key).click().run()
    assert not at.exception, at.exception
    return at


def _session(at: AppTest):
    return at.session_state[STATE_KEY]


# ----------------------------------------------------------------------------- app rendering
def test_welcome_page_renders(isolated_outputs):
    at = _app()
    md = " ".join(m.value for m in at.markdown)
    assert "DataPilot" in md and "How it works" in md and "Reviewer" in md
    assert any("OPENAI_API_KEY" in w.value for w in at.warning)


def test_load_sample_dataset_shows_summary(isolated_outputs):
    at = _click(_app(), "use_sample")
    metrics = {m.label: m.value for m in at.sidebar.metric}
    assert metrics["Rows"] == "6,010" and metrics["Columns"] == "7"
    assert any("**12** missing cells · **10** duplicate rows" in m.value for m in at.sidebar.markdown)
    assert any(b.label.startswith("How did revenue by category change") for b in at.button)
    s = _session(at)
    assert s.dataset_path.exists() and s.dataset_path.is_relative_to(isolated_outputs)


def test_upload_valid_and_invalid_csv(isolated_outputs):
    at = _app()
    at.sidebar.file_uploader[0].upload("mini.csv", b"units,unit_price,discount\n1,10,0.1\n2,5,0\n",
                                       "text/csv").run()
    assert not at.exception
    assert {m.label: m.value for m in at.sidebar.metric}["Rows"] == "2"

    at.sidebar.file_uploader[0].upload("bad.csv", b"a,a\n1,2\n", "text/csv").run()
    assert any("Duplicate column" in e.value for e in at.sidebar.error)










def test_no_api_key_disables_analysis(isolated_outputs):
    at = _click(_app(), "use_sample")
    assert next(b for b in at.button if "Analyze" in b.label).disabled
    assert _session(at).runs == []


def test_reset_session_clears_everything(isolated_outputs):
    at = _click(_app(), "use_sample")
    old = _session(at)
    old_dir = old.session_dir
    assert old_dir.exists()
    at = _click(at, "reset_session")
    new = _session(at)
    assert new.session_id != old.session_id and not new.has_dataset
    assert not old_dir.exists()


# ----------------------------------------------------------------------------- session manager
def test_session_manager_lifecycle(tmp_path, sample_csv_path):
    settings = Settings(_env_file=None, output_dir=tmp_path)
    state: dict = {}
    s = get_session(state, settings)
    with pytest.raises(RuntimeError):
        s.start_run("too early")
    s.load_dataset(sample_csv_path.read_bytes(), "../../sales.csv")
    assert s.dataset_path == tmp_path / "sessions" / s.session_id / "input" / "sales.csv"
    run = s.start_run("  Why?  ")
    assert run.question == "Why?" and s.run_dir(run).is_dir()
    with pytest.raises(ValueError):
        s.start_run("   ")
    # New dataset resets the analysis context.
    s.load_dataset(b"a,b\n1,2\n", "other.csv")
    assert s.runs == [] and s.team_state is None
    assert not (s.session_dir / "input" / "sales.csv").exists()
    new = reset_session(state, settings)
    assert new is not s and not s.session_dir.exists()


def test_cleanup_stale_sessions(tmp_path):
    settings = Settings(_env_file=None, output_dir=tmp_path)
    settings.ensure_dirs()
    old, fresh = settings.sessions_dir / "old", settings.sessions_dir / "fresh"
    old.mkdir(); fresh.mkdir()
    past = time.time() - 48 * 3600
    os.utime(old, (past, past))
    assert cleanup_stale_sessions(settings, max_age_hours=24) == 1
    assert not old.exists() and fresh.exists()


# ----------------------------------------------------------------------------- workflow step logic
def _states(run):
    return dict(workflow_steps(run))


def test_steps_no_run_all_pending():
    assert set(_states(None).values()) == {"pending"}


def test_steps_self_correction_detected():
    run = AnalysisRun(question="q", plan="p", code_versions=["a", "b"], status="reviewing")
    run.executions = [ExecutionRecord(1, 1, "", "KeyError: 'Revenue'", 0.4),
                      ExecutionRecord(2, 0, "ok", "", 0.6)]
    s = _states(run)
    assert run.self_corrected
    assert s["Run"] == "done" and s["Self-correct"] == "done" and s["Review"] == "active"


def test_steps_self_correct_skipped_when_first_run_succeeds():
    run = AnalysisRun(question="q", plan="p", code_versions=["a"], status="awaiting_approval")
    run.executions = [ExecutionRecord(1, 0, "ok", "", 0.5)]
    run.reviews = [ReviewRecord(True, "")]
    s = _states(run)
    assert s["Self-correct"] == "skipped" and s["Review"] == "done" and s["Approve"] == "active"


def test_steps_failure_marks_first_incomplete_step():
    run = AnalysisRun(question="q", plan="p", code_versions=["a"], status="stopped",
                      stop_reason="max execution attempts reached")
    run.executions = [ExecutionRecord(i, 1, "", "err", 0.1) for i in (1, 2, 3)]
    s = _states(run)
    assert s["Run"] == "failed" and not run.self_corrected


def test_timeout_is_not_success():
    assert not ExecutionRecord(1, 0, "", "", 60.0, timed_out=True).succeeded


def test_dataset_glance_is_compact(isolated_outputs):
    at = _click(_app(), "use_sample")
    metrics = {m.label: m.value for m in at.main.metric}
    assert metrics["Months covered"] == "10" and metrics["Revenue"] == "Ready"
    assert all(len(v) <= 12 for v in metrics.values())            # short values fit a metric tile
    assert any("Jan – Oct 2026" in c.value for c in at.caption)
