"""Runs a session's AnalysisEngine on a dedicated background thread.

Streamlit re-executes the whole script on every interaction, so a multi-minute
agent run cannot live inside a script run. Each browser session gets one
`EngineRunner`:

    Streamlit thread                         runner thread (own asyncio loop)
    ----------------                         -------------------------------
    runner.submit(run)          ------>      engine.ask(run)  (agents, sandbox ...)
    render(run) every ~1.5 s    <- reads -   AnalysisRun is updated in place
    runner.approve()/changes()  ------>      HumanGate resolves UserProxyAgent.input_func

A process-wide semaphore caps concurrent analyses (all users) to protect the
server. The team conversation is saved to the session after every question.
"""
from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Callable
from concurrent.futures import Future

from agents.user_proxy import HumanGate
from config import Settings
from core.agent_workflow import AnalysisEngine
from core.models import AnalysisRun
from core.session_manager import RUNNER_KEY, AppSession, stop_runner
from utils.logging_config import get_logger

log = get_logger(__name__)

EngineFactory = Callable[[AppSession, Settings, HumanGate], AnalysisEngine]

_slots_lock = threading.Lock()
_slots: threading.BoundedSemaphore | None = None
_slots_size = 0


def _analysis_slots(size: int) -> threading.BoundedSemaphore:
    global _slots, _slots_size
    with _slots_lock:
        if _slots is None or _slots_size != size:
            _slots, _slots_size = threading.BoundedSemaphore(size), size
        return _slots


def build_engine(session: AppSession, settings: Settings, gate: HumanGate) -> AnalysisEngine:
    """Default factory (real LLM + configured sandbox). Tests replace this module attribute."""
    return AnalysisEngine(session, settings=settings, gate=gate)


class EngineRunner:
    def __init__(self, session: AppSession, settings: Settings | None = None) -> None:
        self.session = session
        self.settings = settings or session.settings
        self.dataset_sha = session.dataset.sha256 if session.dataset else None
        self.gate = HumanGate(timeout_s=self.settings.human_approval_timeout_s)
        self._engine: AnalysisEngine | None = None
        self._future: Future | None = None
        self._closed = False
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop_main, daemon=True,
                                        name=f"datapilot-engine-{session.session_id}")
        self._thread.start()

    # ------------------------------------------------------------------ thread / loop
    def _loop_main(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    @property
    def alive(self) -> bool:
        return self._thread.is_alive() and not self._closed

    @property
    def busy(self) -> bool:
        return self._future is not None and not self._future.done()

    @property
    def waiting_for_human(self) -> bool:
        return self.gate.waiting

    # ------------------------------------------------------------------ work
    async def _ensure_engine(self) -> AnalysisEngine:
        if self._engine is None:
            import core.engine_runner as this  # late lookup so tests can swap the factory
            self._engine = this.build_engine(self.session, self.settings, self.gate)
            if self.session.team_state:
                await self._engine.load_state(self.session.team_state)
        return self._engine

    async def _ask(self, run: AnalysisRun, demo_fault_injection: bool) -> None:
        slots = _analysis_slots(self.settings.max_concurrent_analyses)
        run.status = "queued"
        if not slots.acquire(blocking=False):
            run.add_event("System", "Waiting for a free analysis slot (server is busy)")
            await asyncio.to_thread(slots.acquire)
        try:
            engine = await self._ensure_engine()
            await engine.ask(run, demo_fault_injection=demo_fault_injection)
        finally:
            slots.release()
            await self._save_team_state()

    async def _save_team_state(self) -> None:
        if self._engine is None:
            return
        try:
            state = await self._engine.save_state()
        except Exception:  # state saving must never turn a finished analysis into a failure
            log.exception("Could not save team state for session %s", self.session.session_id)
            return
        if state is not None:
            self.session.team_state = state
            try:
                (self.session.session_dir / "team_state.json").write_text(
                    json.dumps(state, default=str), encoding="utf-8")
            except OSError:
                log.warning("Could not write team_state.json for session %s", self.session.session_id)

    def submit(self, run: AnalysisRun, *, demo_fault_injection: bool = False) -> None:
        if self._closed:
            raise RuntimeError("This analysis session has been closed.")
        if self.busy:
            raise RuntimeError("An analysis is already running for this session.")
        self._future = asyncio.run_coroutine_threadsafe(self._ask(run, demo_fault_injection), self._loop)

    def wait(self, timeout: float | None = None) -> None:
        """Block until the current job finishes (tests / CLI)."""
        if self._future is not None:
            self._future.result(timeout=timeout)

    # ------------------------------------------------------------------ human decisions
    def approve(self) -> bool:
        return self.gate.approve()

    def request_changes(self, feedback: str) -> bool:
        return self.gate.request_changes(feedback)

    def cancel_review(self) -> bool:
        return self.gate.cancel()

    # ------------------------------------------------------------------ shutdown
    def shutdown(self, timeout: float = 15.0) -> None:
        if self._closed:
            return
        self._closed = True
        self.gate.cancel()
        if self._future is not None and not self._future.done():
            self._future.cancel()
        if self._engine is not None and self._loop.is_running():
            try:
                asyncio.run_coroutine_threadsafe(self._engine.close(), self._loop).result(timeout=timeout)
            except Exception:  # best effort: the thread is stopped below regardless
                log.warning("Engine close did not finish cleanly for session %s", self.session.session_id)
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=timeout)
        log.info("Engine runner for session %s stopped", self.session.session_id)


def get_runner(state, session: AppSession) -> EngineRunner:
    """The session's runner; rebuilt if missing, dead, or bound to a different dataset."""
    runner = state.get(RUNNER_KEY)
    current_sha = session.dataset.sha256 if session.dataset else None
    if runner is not None and (not runner.alive or runner.session is not session
                               or runner.dataset_sha != current_sha):
        if runner.busy:
            return runner  # never kill a running analysis implicitly; reset/new upload handles it
        stop_runner(state)
        runner = None
    if runner is None:
        runner = EngineRunner(session)
        state[RUNNER_KEY] = runner
    return runner
