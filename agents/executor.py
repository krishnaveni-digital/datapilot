"""Executor agent: runs the Coder's script in the Docker sandbox.

`SandboxCodeExecutor` implements AutoGen's `CodeExecutor` interface, so the
stock `CodeExecutorAgent` drives it. For every Coder message it:

1. takes the LAST ```python block (a reply must contain exactly one script),
2. enforces MAX_EXECUTION_ATTEMPTS,
3. statically validates the code (core.code_validator) - invalid code is
   returned to the Coder without touching Docker,
4. runs it in a fresh sandbox container (core.sandbox),
5. checks the output contract (results.json present & valid),
6. returns a structured report. Success reports include stdout and
   results.json so the Reviewer sees the real numbers; failure reports include
   the full traceback so the Coder can fix the root cause.
"""
from __future__ import annotations

import asyncio
import json
import shutil
import warnings
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from autogen_agentchat.agents import CodeExecutorAgent
from autogen_core import CancellationToken
from autogen_core.code_executor import CodeBlock, CodeExecutor, CodeResult

from core.code_validator import validate_code
from core.models import ExecutionRecord
from core.review_checks import Check, format_checks, run_checks
from core.sandbox import Sandbox, SandboxResult, collect_artifacts, prepare_job
from utils.logging_config import get_logger

log = get_logger(__name__)

EXECUTOR_NAME = "Executor"
MAX_ATTEMPTS_MARKER = "MAX_EXECUTION_ATTEMPTS_REACHED"
SUCCESS_MARKER = "EXECUTION SUCCEEDED"
FAILURE_MARKER = "EXECUTION FAILED"
_PY = {"python", "py", "python3"}
MAX_RESULTS_IN_MESSAGE = 6_000

ExecutionCallback = Callable[[ExecutionRecord, Path | None], None]
# Authoritative status of the most recent execute_code_blocks() call (read by termination conditions).
# Demo hook: (attempt_number, code) -> (code_to_run, note) or None. See core/fault_injection.py.
FaultInjector = Callable[[int, str], "tuple[str, str] | None"]
ExecStatus = Literal["none", "success", "failed", "timeout", "validation", "contract", "no_code", "max_attempts"]


class SandboxCodeExecutor(CodeExecutor):
    """AutoGen CodeExecutor backed by the DataPilot Docker sandbox."""

    def __init__(self, sandbox: Sandbox, dataset_dir: Path, run_dir: Path, *,
                 max_attempts: int, on_execution: ExecutionCallback | None = None,
                 fault_injector: FaultInjector | None = None,
                 revenue_columns: list[str] | None = None) -> None:
        super().__init__()
        self.sandbox = sandbox
        self.dataset_dir = Path(dataset_dir)
        self.run_dir = Path(run_dir)
        self.max_attempts = max_attempts
        self.on_execution = on_execution
        self.fault_injector = fault_injector
        self.revenue_columns = revenue_columns or []  # columns the dataset's REVENUE RULE requires
        self.attempts = 0
        self.last_success_dir: Path | None = None
        self.last_success_code: str | None = None
        self.last_status: ExecStatus = "none"
        self.last_checks: list[Check] = []

    # ---- CodeExecutor lifecycle (stateless containers, nothing to start/stop) ----
    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    async def restart(self) -> None:
        return None

    def begin_run(self, run_dir: Path, *, max_attempts: int, fault_injector: "FaultInjector | None" = None) -> None:
        """Re-target the executor at a new question (the same team/agents are reused for follow-ups)."""
        self.run_dir = Path(run_dir)
        self.max_attempts = max_attempts
        self.fault_injector = fault_injector
        self.attempts = 0
        self.last_success_dir = None
        self.last_success_code = None
        self.last_status = "none"
        self.last_checks = []

    @property
    def attempts_left(self) -> int:
        return self.max_attempts - self.attempts

    def grant_attempts(self, extra: int) -> None:
        """Allow more attempts (e.g. a new human follow-up/change request on the same run)."""
        self.max_attempts = self.attempts + extra

    # ---- main entry point ------------------------------------------------------
    async def execute_code_blocks(self, code_blocks: list[CodeBlock],
                                  cancellation_token: CancellationToken) -> CodeResult:
        py = [b for b in code_blocks if (b.language or "").strip().lower() in _PY]
        if not py:
            self.last_status = "no_code"
            return CodeResult(exit_code=1, output=f"{FAILURE_MARKER}: no ```python code block found. "
                                                  "Coder: reply with the full script in one ```python block.")
        if len(py) > 1:
            log.info("Coder sent %d python blocks; executing only the last one", len(py))
        code = py[-1].code

        if self.attempts >= self.max_attempts:
            self.last_status = "max_attempts"
            return CodeResult(exit_code=1, output=(
                f"{MAX_ATTEMPTS_MARKER}: all {self.max_attempts} execution attempts have been used. "
                "Execution stopped; the analysis could not be completed automatically."))
        self.attempts += 1
        n, total = self.attempts, self.max_attempts
        job_dir = self.run_dir / f"attempt_{n}"
        if job_dir.exists():
            shutil.rmtree(job_dir)

        validation = validate_code(code)
        if not validation.ok:
            self.last_status = "validation"
            msg = f"{FAILURE_MARKER} (attempt {n}/{total}, code validation)\n{validation.feedback()}"
            self._record(ExecutionRecord(attempt=n, exit_code=1, stdout="", stderr=validation.feedback(),
                                         duration_s=0.0, kind="validation", code=code), None)
            return CodeResult(exit_code=1, output=msg)

        demo_note = None
        if self.fault_injector is not None:
            injected = self.fault_injector(n, code)
            if injected is not None:
                code, demo_note = injected
                log.warning("DEMO fault injection on attempt %d: %s", n, demo_note)

        job = prepare_job(code, self.dataset_dir, job_dir)
        result: SandboxResult = await asyncio.to_thread(self.sandbox.run, job)
        art = collect_artifacts(job.output_dir)
        charts = [str(p) for p in art.charts]

        if not result.succeeded:
            self.last_status = "timeout" if result.timed_out else "failed"
            head = (f"EXECUTION TIMED OUT (attempt {n}/{total}) after {result.duration_s}s"
                    if result.timed_out else
                    f"{FAILURE_MARKER} (attempt {n}/{total}, exit code {result.exit_code}, {result.duration_s}s)")
            parts = [head]
            if demo_note:
                parts.append(f"[DEMO FAULT INJECTION] {demo_note}")
            parts += ["STDERR:", result.stderr.strip() or "(empty)"]
            if result.stdout.strip():
                parts += ["STDOUT (before the error):", result.stdout.strip()[-3000:]]
            self._record(ExecutionRecord(attempt=n, exit_code=result.exit_code, stdout=result.stdout,
                                         stderr=result.stderr, duration_s=result.duration_s,
                                         timed_out=result.timed_out, artifacts=charts, code=code), job_dir)
            return CodeResult(exit_code=result.exit_code or 1, output="\n".join(parts))

        if art.results is None:
            self.last_status = "contract"
            problem = art.results_error or "results.json missing"
            msg = (f"{FAILURE_MARKER} (attempt {n}/{total}, output contract): the script ran without errors but "
                   f"{problem} The script MUST write a JSON object to /output/results.json.\n"
                   f"STDOUT:\n{result.stdout.strip()[-3000:]}")
            self._record(ExecutionRecord(attempt=n, exit_code=1, stdout=result.stdout, stderr=problem,
                                         duration_s=result.duration_s, artifacts=charts, kind="contract",
                                         code=code), job_dir)
            return CodeResult(exit_code=1, output=msg)

        self.last_success_dir, self.last_success_code = job_dir, code
        self.last_status = "success"
        results_txt = json.dumps(art.results, indent=2, default=str)
        if len(results_txt) > MAX_RESULTS_IN_MESSAGE:
            results_txt = results_txt[:MAX_RESULTS_IN_MESSAGE] + "\n... [truncated]"
        parts = [f"{SUCCESS_MARKER} (attempt {n}/{total}, exit code 0, {result.duration_s}s)",
                 "STDOUT:", result.stdout.strip() or "(empty)",
                 "RESULTS.JSON:", results_txt,
                 "CHARTS CREATED:", "\n".join(f"- charts/{Path(c).name}" for c in charts) or "- none"]
        if art.chart_meta:
            parts.append("CHART METADATA (captured from the rendered matplotlib figures):")
            for m in art.chart_meta:
                axes = "; ".join(f"title='{a.get('title', '')}', x='{a.get('xlabel', '')}', y='{a.get('ylabel', '')}'"
                                 for a in m.get("axes", []) if a.get("has_data"))
                sup = f" suptitle='{m['suptitle']}'" if m.get("suptitle") else ""
                parts.append(f"- {m.get('file')}:{sup} {axes}")
        self.last_checks = run_checks(art.results, art.charts, art.chart_meta,
                                      code=code, revenue_columns=self.revenue_columns)
        parts += ["AUTOMATED CHECKS:", format_checks(self.last_checks)]
        if art.rejected:
            parts += ["REJECTED OUTPUT FILES:", "\n".join(f"- {r}" for r in art.rejected)]
        if result.stderr.strip():
            parts += ["WARNINGS (stderr):", result.stderr.strip()[-2000:]]
        self._record(ExecutionRecord(attempt=n, exit_code=0, stdout=result.stdout, stderr=result.stderr,
                                     duration_s=result.duration_s, artifacts=charts, code=code), job_dir)
        return CodeResult(exit_code=0, output="\n".join(parts))

    def _record(self, record: ExecutionRecord, job_dir: Path | None) -> None:
        if self.on_execution is not None:
            self.on_execution(record, job_dir)


def create_executor_agent(executor: SandboxCodeExecutor) -> CodeExecutorAgent:
    # AutoGen warns when no per-execution `approval_func` is set. That is intentional here:
    # code is gated by static validation + the isolated sandbox, and the HUMAN approves the
    # reviewed *results* (Phase 9). Asking a non-technical user to approve raw Python before
    # every run would add no safety. The warning is suppressed only for this constructor.
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="No approval function set for CodeExecutorAgent")
        return CodeExecutorAgent(
            name=EXECUTOR_NAME,
            code_executor=executor,
            description="Executes the Coder's Python script in an isolated Docker sandbox and reports the output.",
            sources=["Coder"],             # only ever execute code written by the Coder
            supported_languages=["python"],  # never shell
        )
