"""Agent workflow engine.

One `AnalysisEngine` per user session owns ONE AutoGen team, reused for every
question in the session (same dataset, same conversation):

    ask(run)  ->  team.run_stream(question)          Planner -> [Coder <-> Executor] -> Reviewer ...
              ->  Reviewer APPROVED                  status = awaiting_approval
              ->  UserProxyAgent asks the human      (HumanGate, resolved by the UI - no input())
                    APPROVE   -> status = approved
                    CHANGES   -> team.run_stream(change request from UserProxy)  -> review -> ask again
              ->  follow-up question = ask(new run)   same team, turn order reset to the Planner

Everything that actually happens is recorded into the AnalysisRun the UI renders.
`AnalysisWorkflow` is a thin one-question wrapper kept for callers/tests that
need no human gate.
"""
from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from pathlib import Path

from autogen_agentchat.base import TaskResult
from autogen_agentchat.messages import BaseChatMessage, TextMessage
from autogen_core import CancellationToken
from autogen_core.models import ChatCompletionClient

from agents.coder import CODER_NAME, create_coder, extract_code, extract_fix_note
from agents.executor import EXECUTOR_NAME, SandboxCodeExecutor, create_executor_agent
from agents.llm import LLMConfigurationError, build_model_client
from agents.planner import PLANNER_NAME, create_planner, parse_plan, validate_plan
from agents.prompting import build_task_message
from agents.reviewer import (REVIEWER_NAME, extract_json, check_grounding, create_reviewer, parse_final_answer,
                             parse_review)
from agents.team import AnalysisTeam, build_team
from agents.user_proxy import (USER_PROXY_NAME, HumanGate, approval_request_message, change_request_message,
                               create_user_proxy, follow_up_message, parse_human_decision)
from config import Settings, get_settings
from core.fault_injection import ColumnTypoInjector
from core.models import AnalysisRun, ExecutionRecord, FinalAnswer, ReviewRecord
from core.output_manager import save_working_outputs, verify_reproducibility, write_metadata
from core.report_generator import generate_report
from core.review_checks import has_failures
from core.sandbox import Sandbox, SandboxUnavailable, get_sandbox
from core.session_manager import AppSession
from utils.logging_config import get_logger
from utils.security import redact_secrets

log = get_logger(__name__)
ProgressCallback = Callable[[AnalysisRun], None]
MAX_CHANGE_ROUNDS = 3


def _last_error_line(stderr: str) -> str:
    lines = [ln.strip() for ln in stderr.strip().splitlines() if ln.strip()]
    for ln in reversed(lines):
        if "Error" in ln or "Exception" in ln:
            return ln[:200]
    return lines[-1][:200] if lines else "unknown error"


def _short_error(exc: BaseException, max_len: int = 300) -> str:
    """One readable line for the UI. AutoGen wraps agent errors in a RuntimeError whose text includes a full
    'Traceback:' - that belongs in the logs (log.exception), not in front of a business user."""
    text = str(exc).split("\nTraceback:", 1)[0].strip()
    first = text.splitlines()[0] if text else type(exc).__name__
    msg = first if first.startswith(type(exc).__name__) else f"{type(exc).__name__}: {first}"
    if "APIConnectionError" in msg:
        msg += " - could not reach the LLM provider (check internet access / OPENAI_BASE_URL)."
    return msg[:max_len]


def reset_turn_order(state: dict) -> dict:
    """Set every RoundRobin manager's next speaker to its first participant (recursively, incl. nested
    teams), so a new question always starts with the Planner and the inner loop with the Coder."""
    if isinstance(state, dict):
        for key, value in state.items():
            if key == "next_speaker_index":
                state[key] = 0
            else:
                reset_turn_order(value)
    elif isinstance(state, list):
        for item in state:
            reset_turn_order(item)
    return state


class AnalysisEngine:
    def __init__(self, session: AppSession, *, settings: Settings | None = None,
                 model_client: ChatCompletionClient | None = None, sandbox: Sandbox | None = None,
                 include_reviewer: bool = True, gate: HumanGate | None = None,
                 on_progress: ProgressCallback | None = None) -> None:
        if not session.has_dataset or session.dataset_path is None:
            raise RuntimeError("No dataset loaded for this session.")
        self.session = session
        self.settings = settings or session.settings or get_settings()
        self._model_client = model_client
        self._owns_client = model_client is None
        self._sandbox = sandbox
        self.include_reviewer = include_reviewer
        self.gate = gate
        self.on_progress = on_progress
        self.executor: SandboxCodeExecutor | None = None
        self.user_proxy = create_user_proxy(gate) if gate is not None else None
        self._team: AnalysisTeam | None = None
        self._questions_asked = 0
        self.run: AnalysisRun | None = None
        self.run_dir: Path | None = None
        self.injector: ColumnTypoInjector | None = None
        self._seen_ids: set[str] = set()
        self._round_review_start = 0
        self._answer_missing = False

    # ------------------------------------------------------------------ construction
    def _revenue_columns(self) -> list[str]:
        s = self.session.profile.sales_schema
        if s is None or s.revenue_source != "formula":
            return []
        return [s.mapping[k] for k in ("units", "unit_price", "discount") if k in s.mapping]

    def _ensure_team(self) -> AnalysisTeam:
        if self._team is not None:
            return self._team
        client = self._model_client or build_model_client(self.settings)
        self._model_client = client
        sandbox = self._sandbox or get_sandbox(self.settings)
        sandbox.check()
        self.executor = SandboxCodeExecutor(
            sandbox, self.session.dataset_path.parent, self.run_dir or self.session.session_dir,
            max_attempts=self.settings.max_execution_attempts, on_execution=self._on_execution,
            revenue_columns=self._revenue_columns())
        reviewer = create_reviewer(client) if self.include_reviewer else None
        self._team = build_team(
            planner=create_planner(client), coder=create_coder(client),
            executor_agent=create_executor_agent(self.executor), executor=self.executor,
            reviewer=reviewer, max_messages=self.settings.max_agent_messages)
        return self._team

    @property
    def team(self) -> AnalysisTeam | None:
        return self._team

    # ------------------------------------------------------------------ helpers
    def _progress(self) -> None:
        if self.on_progress is not None and self.run is not None:
            self.on_progress(self.run)

    def _on_execution(self, record: ExecutionRecord, job_dir: Path | None) -> None:
        self.run.executions.append(record)

    def _previous_answers(self) -> list[tuple[str, str]]:
        return [(r.question, r.final_answer.direct_answer) for r in self.session.runs
                if r is not self.run and r.final_answer is not None and r.status == "approved"]

    def _evidence_text(self) -> str:
        ex = self.executor
        parts = []
        ok = [e for e in self.run.executions if e.succeeded]
        if ok:
            parts.append(ok[-1].stdout)
        if ex is not None and ex.last_success_dir is not None:
            rj = ex.last_success_dir / "output" / "results.json"
            if rj.exists():
                parts.append(rj.read_text(encoding="utf-8"))
        return "\n".join(parts)

    def _results_json(self) -> dict:
        ex = self.executor
        if ex is None or ex.last_success_dir is None:
            return {}
        rj = ex.last_success_dir / "output" / "results.json"
        try:
            return json.loads(rj.read_text(encoding="utf-8")) if rj.exists() else {}
        except json.JSONDecodeError:
            return {}

    def _fill_missing_metrics(self, answer: FinalAnswer) -> None:
        """If the Reviewer gave no headline metrics, show up to 4 straight from results.json (exact values)."""
        if answer.metrics:
            return
        metrics = self._results_json().get("metrics", {})
        for key, value in list(metrics.items())[:4] if isinstance(metrics, dict) else []:
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                label = key.replace("_", " ").strip().capitalize()
                shown = f"{value:,.2f}" if isinstance(value, float) else f"{value:,}"
                answer.metrics.append({"label": label, "value": shown})

    @property
    def _approved_this_round(self) -> bool:
        new = self.run.reviews[self._round_review_start:]
        return bool(new) and new[-1].approved

    # ------------------------------------------------------------------ message handling
    def _handle(self, msg: BaseChatMessage) -> None:
        run = self.run
        text = msg.to_text()
        if msg.id not in self._seen_ids:
            self._seen_ids.add(msg.id)
            run.messages_used = len(self._seen_ids)
        if msg.models_usage is not None:
            run.prompt_tokens += msg.models_usage.prompt_tokens
            run.completion_tokens += msg.models_usage.completion_tokens
        if msg.source in ("user", USER_PROXY_NAME):
            return

        if msg.source == PLANNER_NAME:
            plan = parse_plan(text)
            if plan.is_update:
                run.plan = (run.plan or "") + f"\n\n---\n**Plan update:**\n\n{text}"
                run.add_event("Planner", "Plan updated based on feedback", content=text)
            else:
                run.plan = text
                run.add_event("Planner", "Analysis plan created", content=text)
                for problem in validate_plan(plan, self.session.profile):
                    run.add_event("System", f"Plan check: {problem}", kind="error")
                if plan.clarifications:
                    run.clarifications = plan.clarifications
                    run.add_event("Planner", "Needs clarification before analysing",
                                  content="\n".join(plan.clarifications))
                    self._team.external_stop.set()
            run.status = "coding"

        elif msg.source == CODER_NAME:
            code = extract_code(text)
            fix = extract_fix_note(text)
            prev_failed = bool(run.executions) and not run.executions[-1].succeeded
            if code:
                run.code_versions.append(code)
                if prev_failed:
                    summary = f"Corrected an execution error: {fix}" if fix else \
                        "Corrected an execution error (no root-cause note given)"
                elif fix:
                    summary = f"Revised the code: {fix}"
                elif len(run.reviews) > self._round_review_start and not run.reviews[-1].approved:
                    summary = "Revised the code after Reviewer feedback"
                else:
                    summary = "Python code generated"
                run.add_event("Coder", summary, content=code, kind="code")
            else:
                run.add_event("Coder", "Replied without a code block", content=text)
            run.status = "executing"

        elif msg.source == EXECUTOR_NAME:
            self._handle_execution(text)

        elif msg.source == REVIEWER_NAME:
            self._handle_review(text)
        self._progress()

    def _handle_execution(self, text: str) -> None:
        run, ex = self.run, self.executor
        status = ex.last_status
        rec = run.executions[-1] if run.executions else None
        corrected = any(not e.succeeded for e in run.executions[:-1])
        if status == "success":
            run.add_event("Executor", "Corrected code executed successfully" if corrected
                          else "Code executed successfully", content=text, kind="execution")
            fails = [c.message for c in ex.last_checks if c.status == "FAIL"]
            if fails:
                run.add_event("System", f"Automated checks found {len(fails)} problem(s): {fails[0]}",
                              content="\n".join(fails), kind="error")
            run.status = "reviewing" if self.include_reviewer else "executing"
        elif status == "max_attempts":
            run.add_event("Executor", f"Stopped: all {ex.max_attempts} execution attempts used",
                          content=text, kind="error")
        elif status == "validation":
            run.add_event("Executor", "Code rejected by safety validation (not executed)", content=text, kind="error")
            run.status = "correcting"
        elif status == "no_code":
            run.add_event("Executor", "No Python code to run", content=text, kind="error")
        else:
            label = "Execution timed out" if status == "timeout" else "Execution failed"
            if run.demo_fault_injection and "[DEMO FAULT INJECTION]" in text:
                run.add_event("System", "Demo: a deliberate bug was injected into this attempt", kind="error")
            run.add_event("Executor", f"{label}: {_last_error_line(rec.stderr) if rec else ''}",
                          content=text, kind="error")
            run.status = "correcting"

    def _handle_review(self, text: str) -> None:
        run, ex = self.run, self.executor
        verdict = parse_review(text)
        if not verdict.approved:
            run.reviews.append(ReviewRecord(approved=False, feedback=verdict.feedback))
            first = verdict.bullets[0] if verdict.bullets else verdict.feedback.splitlines()[0][:160]
            run.add_event("Reviewer", f"FEEDBACK: {first}", content=text, kind="review")
            run.status = "coding"
            return
        if ex is None or ex.last_status != "success" or ex.last_success_code is None:
            run.reviews.append(ReviewRecord(approved=False, feedback="Approval rejected by DataPilot: the latest "
                                                                     "execution did not succeed."))
            run.add_event("System", "Reviewer approval ignored: no successful execution to approve", kind="error")
            return
        if has_failures(ex.last_checks):
            fails = "; ".join(c.message for c in ex.last_checks if c.status == "FAIL")
            run.reviews.append(ReviewRecord(approved=False, feedback=f"Approval rejected by DataPilot: automated "
                                                                     f"checks failed ({fails})."))
            run.add_event("System", "Reviewer approval overridden: automated checks still failing",
                          content=fails, kind="error")
            return
        run.reviews.append(ReviewRecord(approved=True, feedback=verdict.answer_error or ""))
        run.add_event("Reviewer", "APPROVED", content=text, kind="review")
        if verdict.final_answer is not None:
            run.final_answer = verdict.final_answer
            run.ungrounded_numbers = check_grounding(verdict.final_answer, self._evidence_text())
            if run.ungrounded_numbers:
                run.add_event("System", "Some numbers in the answer could not be traced to the executed output: "
                              + ", ".join(run.ungrounded_numbers[:6]), kind="error")
        else:
            # Repaired after the round by asking the Reviewer for the FINAL ANSWER json (_repair_final_answer).
            self._answer_missing = True
            run.final_answer = FinalAnswer(direct_answer="The Reviewer approved the analysis but did not write a "
                                                         "summary. See the execution output and charts.")
            run.add_event("System", verdict.answer_error or "Final answer missing", kind="error")
        run.status = "awaiting_approval"

    async def _repair_final_answer(self) -> None:
        """The Reviewer approved but omitted the FINAL ANSWER json: ask it once, directly, for just that."""
        reviewer = self._team.reviewer if self._team else None
        if not self._answer_missing or reviewer is None:
            return
        self._answer_missing = False
        req = TextMessage(source="DataPilot", content=(
            "You approved the analysis but did not include the FINAL ANSWER. Reply now with ONLY the line "
            "'FINAL ANSWER:' followed by ONE ```json block in the required structure, for the question: "
            f"\"{self.run.question}\". Copy every number exactly from the latest RESULTS.JSON / STDOUT."))
        resp = await reviewer.on_messages([req], CancellationToken())
        msg = resp.chat_message
        if msg.models_usage is not None:
            self.run.prompt_tokens += msg.models_usage.prompt_tokens
            self.run.completion_tokens += msg.models_usage.completion_tokens
        data = extract_json(msg.to_text())
        try:
            answer = parse_final_answer(data) if data is not None else None
        except ValueError:
            answer = None
        if answer is None:
            self.run.add_event("System", "The Reviewer still did not provide a usable final answer", kind="error")
            return
        self.run.final_answer = answer
        self.run.ungrounded_numbers = check_grounding(answer, self._evidence_text())
        self.run.add_event("Reviewer", "Final answer provided on request", content=msg.to_text(), kind="review")
        if self.run.ungrounded_numbers:
            self.run.add_event("System", "Some numbers in the answer could not be traced to the executed output: "
                               + ", ".join(self.run.ungrounded_numbers[:6]), kind="error")

    # ------------------------------------------------------------------ outputs & status
    def _save_outputs(self) -> None:
        ex = self.executor
        save_working_outputs(self.run, self.run_dir, code=ex.last_success_code if ex else None,
                             success_dir=ex.last_success_dir if ex else None)

    def _write_metadata(self) -> None:
        ds = self.session.dataset
        try:
            write_metadata(self.run, self.run_dir, dataset_name=ds.filename, dataset_sha256=ds.sha256)
        except OSError:
            log.warning("Could not write metadata for run %s", self.run.run_id)

    async def _finalize_approved(self) -> None:
        """After BOTH approvals: prove reproducibility, then write metadata and the PDF report."""
        run = self.run
        last_ok = next((e for e in reversed(run.executions) if e.succeeded), None)
        repro = await asyncio.to_thread(verify_reproducibility, self.executor.sandbox,
                                        self.session.dataset_path.parent, self.run_dir,
                                        last_ok.stdout if last_ok else None)
        run.reproducibility = repro.to_dict()
        run.add_event("System", ("Reproducibility check passed: " if repro.identical
                                 else "Reproducibility check FAILED: ") + repro.detail,
                      kind="execution" if repro.identical else "error")
        self._write_metadata()
        ds = self.session.dataset
        try:
            path = await asyncio.to_thread(generate_report, run, self.run_dir, dataset_name=ds.filename,
                                           n_rows=ds.n_rows, n_cols=ds.n_cols)
        except Exception as exc:  # a report failure must not revoke an approved analysis; surface it instead
            log.exception("PDF report failed for run %s", run.run_id)
            run.add_event("System", redact_secrets(f"PDF report could not be generated: {type(exc).__name__}: {exc}"), kind="error")
        else:
            run.report_path = str(path)
            run.add_event("System", "PDF report generated (reports/final_report.pdf)")
        self._write_metadata()
        self._progress()

    def _finish_round(self, stop_reason: str | None) -> None:
        run, ex = self.run, self.executor
        run.stop_reason = stop_reason
        self._save_outputs()
        attempts_exhausted = (ex is not None and ex.last_status != "success"
                              and (ex.last_status == "max_attempts" or ex.attempts >= ex.max_attempts))
        if run.clarifications:
            run.status = "stopped"
            run.stop_reason = "The Planner needs clarification: " + " ".join(run.clarifications)
        elif self._approved_this_round and run.final_answer is not None:
            run.status = "awaiting_approval"
            run.stop_reason = "Reviewer approved the analysis"
        elif attempts_exhausted:
            run.status = "failed"
            run.error = (f"The code could not be fixed automatically within {ex.max_attempts} execution "
                         "attempts. Try rephrasing the question or check the data-quality warnings.")
        elif ex is not None and ex.last_status == "success" and not self.include_reviewer:
            run.status = "stopped"
            run.stop_reason = "Code executed successfully (Reviewer not enabled in this mode)"
        else:
            run.status = "stopped"
            run.final_answer = run.final_answer if self._approved_this_round else None
            if run.messages_used >= self.settings.max_agent_messages:
                run.stop_reason = (f"Reached the {self.settings.max_agent_messages}-message limit before the "
                                   "Reviewer approved the analysis. Results are NOT approved.")
            elif run.reviews[self._round_review_start:] and not self._approved_this_round:
                run.stop_reason = "The Reviewer did not approve the analysis. Results are NOT approved."
        self._progress()

    # ------------------------------------------------------------------ team rounds
    async def _run_round(self, task: str | TextMessage) -> None:
        team = self._ensure_team()
        self._seen_ids = set()
        self._round_review_start = len(self.run.reviews)
        self._answer_missing = False
        stop_reason = None
        async for item in team.team.run_stream(task=task):
            if isinstance(item, TaskResult):
                stop_reason = item.stop_reason
            elif isinstance(item, BaseChatMessage):
                self._handle(item)
        if self._approved_this_round:
            await self._repair_final_answer()
            if self.run.final_answer is not None:
                self._fill_missing_metrics(self.run.final_answer)
        self._finish_round(stop_reason)

    async def _reset_turn_order(self) -> None:
        state = await self._team.team.save_state()
        await self._team.team.load_state(reset_turn_order(state))

    async def _human_review_loop(self) -> None:
        run = self.run
        rounds = 0
        while run.status == "awaiting_approval" and self.user_proxy is not None:
            prompt = TextMessage(content=approval_request_message(run.question, run.final_answer),
                                 source="DataPilot")
            run.add_event("UserProxy", "Waiting for your approval", content=prompt.content, kind="approval")
            self._progress()
            resp = await self.user_proxy.on_messages([prompt], CancellationToken())
            decision = parse_human_decision(resp.chat_message.to_text())
            if decision.kind == "approve":
                run.human_decision, run.status = "approved", "approved"
                run.stop_reason = "Approved by the Reviewer and by you"
                run.add_event("UserProxy", "Human approved the analysis", kind="approval")
                self._progress()
                await self._finalize_approved()
                break
            if decision.kind == "cancel":
                run.status, run.stop_reason = "stopped", "Cancelled by the user before approval"
                run.add_event("UserProxy", "Human cancelled the review", kind="approval")
                break
            rounds += 1
            run.human_decision, run.human_feedback = "changes_requested", decision.feedback
            run.add_event("UserProxy", f"Human requested changes: {decision.feedback[:120]}",
                          content=decision.feedback, kind="approval")
            if rounds > MAX_CHANGE_ROUNDS:
                run.status = "stopped"
                run.stop_reason = f"Stopped after {MAX_CHANGE_ROUNDS} change requests. Ask a new question to continue."
                break
            run.status = "changes_requested"
            run.final_answer, run.ungrounded_numbers = None, []
            self.executor.grant_attempts(self.settings.max_execution_attempts)
            self._progress()
            await self._run_round(TextMessage(content=change_request_message(run.question, decision.feedback),
                                              source=USER_PROXY_NAME))
        self._progress()

    # ------------------------------------------------------------------ public API
    async def ask(self, run: AnalysisRun, *, demo_fault_injection: bool = False) -> AnalysisRun:
        """Answer one question (first or follow-up) in this session's team, including the human gate."""
        self.run, self.run_dir = run, self.session.run_dir(run)
        run.demo_fault_injection = demo_fault_injection
        run.status = "planning"
        self._progress()
        try:
            self._ensure_team()
            self.injector = (ColumnTypoInjector([c.name for c in self.session.profile.columns])
                             if demo_fault_injection else None)
            self.executor.begin_run(self.run_dir, max_attempts=self.settings.max_execution_attempts,
                                    fault_injector=self.injector)
            if self._questions_asked == 0:
                task: str | TextMessage = build_task_message(run.question, self.session.profile,
                                                             previous_questions=self._previous_answers())
            else:
                await self._reset_turn_order()
                task = TextMessage(content=follow_up_message(run.question, self._previous_answers()),
                                   source=USER_PROXY_NAME)
                run.add_event("UserProxy", "Follow-up question sent to the same agent team", content=task.content)
            self._questions_asked += 1
            await self._run_round(task)
            await self._human_review_loop()
            self._write_metadata()
        except (LLMConfigurationError, SandboxUnavailable) as exc:
            run.status, run.error = "failed", redact_secrets(str(exc))
            run.add_event("System", f"Could not start the analysis: {run.error}", kind="error")
            self._progress()
        except Exception as exc:  # boundary of a background job: record, log with traceback, surface to UI
            log.exception("Workflow for run %s crashed", run.run_id)
            run.status, run.error = "failed", redact_secrets(f"Unexpected error: {_short_error(exc)}")
            run.add_event("System", run.error, kind="error")
            self._progress()
        return run

    async def load_state(self, state: dict) -> None:
        """Restore a saved team conversation (e.g. after the background runner was rebuilt)."""
        team = self._ensure_team()
        await team.team.load_state(state)
        self._questions_asked = max(self._questions_asked, 1)  # next question is a follow-up

    async def save_state(self) -> dict | None:
        return await self._team.team.save_state() if self._team is not None else None

    async def close(self) -> None:
        if self.gate is not None:
            self.gate.cancel()
        if self._owns_client and self._model_client is not None:
            await self._model_client.close()
            self._model_client = None


class AnalysisWorkflow:
    """One question, no human gate (stops at 'awaiting_approval'). Used by the demo CLI and tests."""

    def __init__(self, session: AppSession, run: AnalysisRun, *, settings: Settings | None = None,
                 model_client: ChatCompletionClient | None = None, sandbox: Sandbox | None = None,
                 include_reviewer: bool = True, demo_fault_injection: bool = False,
                 on_progress: ProgressCallback | None = None) -> None:
        self.run, self.demo = run, demo_fault_injection
        self.engine = AnalysisEngine(session, settings=settings, model_client=model_client, sandbox=sandbox,
                                     include_reviewer=include_reviewer, on_progress=on_progress)
        self.run_dir = session.run_dir(run)

    @property
    def injector(self):
        return self.engine.injector

    @property
    def executor(self):
        return self.engine.executor

    async def execute(self) -> AnalysisRun:
        try:
            return await self.engine.ask(self.run, demo_fault_injection=self.demo)
        finally:
            await self.engine.close()
