"""Per-browser-session state, independent of Streamlit.

`get_session(state)` accepts any MutableMapping (Streamlit's `st.session_state`
in the app, a plain dict in tests). Each session owns a directory:

    outputs/sessions/<session_id>/
        input/<dataset>.csv        # the uploaded file - later mounted READ-ONLY into the sandbox
        runs/<run_id>/             # per-question scripts, charts, results, reports
"""
from __future__ import annotations

import shutil
import time
from collections.abc import MutableMapping
from dataclasses import dataclass, field
from pathlib import Path

from config import Settings, get_settings
from core.data_loader import LoadedDataset, load_csv
from core.data_profiler import DatasetProfile, profile_dataframe
from core.models import AnalysisRun
from utils.helpers import new_session_id
from utils.logging_config import get_logger

log = get_logger(__name__)
STATE_KEY = "datapilot_session"
RUNNER_KEY = "datapilot_runner"   # background EngineRunner (see core/engine_runner.py)


def _within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


@dataclass
class AppSession:
    settings: Settings
    session_id: str = field(default_factory=new_session_id)
    dataset: LoadedDataset | None = None
    profile: DatasetProfile | None = None
    dataset_path: Path | None = None
    runs: list[AnalysisRun] = field(default_factory=list)
    team_state: dict | None = None  # serialized AutoGen team state (Phase 10)

    @property
    def session_dir(self) -> Path:
        return self.settings.sessions_dir / self.session_id

    @property
    def has_dataset(self) -> bool:
        return self.dataset is not None

    @property
    def current_run(self) -> AnalysisRun | None:
        return self.runs[-1] if self.runs else None

    def run_dir(self, run: AnalysisRun) -> Path:
        d = self.session_dir / "runs" / run.run_id
        d.mkdir(parents=True, exist_ok=True)
        return d

    def load_dataset(self, data: bytes, filename: str) -> LoadedDataset:
        """Validate, profile and persist an upload. Raises DatasetValidationError."""
        ds = load_csv(data, filename, self.settings)
        profile = profile_dataframe(ds.df, ds.filename)
        input_dir = self.session_dir / "input"
        if input_dir.exists():
            shutil.rmtree(input_dir)
        input_dir.mkdir(parents=True)
        path = input_dir / ds.filename
        path.write_bytes(data)
        # A new dataset is a new analysis context: earlier answers no longer apply.
        self.dataset, self.profile, self.dataset_path = ds, profile, path
        self.runs, self.team_state = [], None
        log.info("Session %s: dataset %s stored", self.session_id, ds.filename)
        return ds

    def start_run(self, question: str) -> AnalysisRun:
        if not self.has_dataset:
            raise RuntimeError("Upload a dataset before asking a question.")
        question = question.strip()
        if not question:
            raise ValueError("The question is empty.")
        run = AnalysisRun(question=question)
        self.runs.append(run)
        self.run_dir(run)
        return run

    def destroy(self) -> None:
        d = self.session_dir
        if d.exists() and _within(d, self.settings.sessions_dir):
            shutil.rmtree(d, ignore_errors=True)


def get_session(state: MutableMapping, settings: Settings | None = None) -> AppSession:
    if STATE_KEY not in state:
        state[STATE_KEY] = AppSession(settings=settings or get_settings())
    return state[STATE_KEY]


def stop_runner(state: MutableMapping) -> None:
    runner = state.pop(RUNNER_KEY, None)
    if runner is not None:
        runner.shutdown()


def reset_session(state: MutableMapping, settings: Settings | None = None) -> AppSession:
    stop_runner(state)  # stop the agent thread before deleting its files
    old = state.pop(STATE_KEY, None)
    if old is not None:
        old.destroy()
    return get_session(state, settings)


def cleanup_stale_sessions(settings: Settings | None = None, max_age_hours: float = 24) -> int:
    """Delete session directories untouched for `max_age_hours`. Returns the count removed."""
    settings = settings or get_settings()
    root = settings.sessions_dir
    if not root.exists():
        return 0
    cutoff = time.time() - max_age_hours * 3600
    removed = 0
    for d in root.iterdir():
        if d.is_dir() and _within(d, root) and d.stat().st_mtime < cutoff:
            shutil.rmtree(d, ignore_errors=True)
            removed += 1
    return removed
