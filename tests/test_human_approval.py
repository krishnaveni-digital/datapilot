"""Phase 9: UserProxy + human approval gate, change requests, follow-up questions in the same session."""
import asyncio
import threading

import pytest
from autogen_agentchat.agents import UserProxyAgent
from autogen_core import CancellationToken
from autogen_ext.models.replay import ReplayChatCompletionClient

from agents.user_proxy import (HumanGate, approval_request_message, change_request_message, create_user_proxy,
                               follow_up_message, parse_human_decision)
from config import Settings, get_settings
from core.agent_workflow import AnalysisEngine, reset_turn_order
from core.models import FinalAnswer
from core.session_manager import get_session
from tests.test_reviewer import APPROVE
from tests.test_workflow import BUGGY, PLAN, REFERENCE, ScriptedSandbox, FAIL, _py
from tests.test_workflow_review import FEEDBACK, PLAN_UPDATE, EvidenceSandbox

FOLLOW_PLAN = PLAN.replace("Compute revenue by category for Aug and Sep.", "Compute revenue by region.")


class RecordingReplay(ReplayChatCompletionClient):
    """Scripted model that also records what each call received (to verify context/memory)."""

    def __init__(self, replies):
        super().__init__(replies)
        self.calls: list[list[str]] = []

    async def create(self, messages, **kw):
        self.calls.append([f"{getattr(m, 'source', 'system')}: {str(m.content)[:60]}" for m in messages])
        return await super().create(messages, **kw)


@pytest.fixture
def session(tmp_path, sample_csv_path):
    s = Settings(_env_file=None, output_dir=tmp_path, max_agent_messages=12, max_execution_attempts=4)
    sess = get_session({}, s)
    sess.load_dataset(sample_csv_path.read_bytes(), "sales_2026.csv")
    return sess


async def _ask(engine, run, gate, decisions, timeout=900.0):
    """Runs engine.ask() while playing the human: each time the gate opens, apply the next decision.
    Stops driving as soon as the engine finishes (e.g. the Reviewer never approved)."""
    task = asyncio.ensure_future(engine.ask(run))
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    pending = list(decisions)
    while not task.done():
        if loop.time() > deadline:
            task.cancel()
            raise AssertionError("timed out waiting for the workflow")
        if gate.waiting:
            assert pending, "the workflow asked for more human decisions than scripted"
            d = pending.pop(0)
            if d == "approve":
                assert gate.approve()
            elif d == "cancel":
                assert gate.cancel()
            else:
                assert gate.request_changes(d)
        await asyncio.sleep(0.02)
    return await task


# ============================================================================= gate & decision parsing
async def test_gate_resolves_from_another_thread():
    gate = HumanGate()
    assert not gate.waiting and gate.approve() is False   # nothing to approve yet
    task = asyncio.ensure_future(gate.input_func("approve?"))
    await asyncio.sleep(0.01)
    assert gate.waiting and gate.prompt == "approve?"
    t = threading.Thread(target=gate.request_changes, args=("show by quarter",))
    t.start(); t.join()
    assert await asyncio.wait_for(task, 2) == "CHANGES: show by quarter"
    assert not gate.waiting


async def test_gate_cancellation_token_cancels():
    gate, token = HumanGate(), CancellationToken()
    task = asyncio.ensure_future(gate.input_func("?", token))
    await asyncio.sleep(0.01)
    token.cancel()
    assert await asyncio.wait_for(task, 2) == "CANCEL"


def test_gate_rejects_empty_change_request():
    with pytest.raises(ValueError):
        HumanGate().request_changes("   ")


@pytest.mark.parametrize("text,kind,fb", [
    ("APPROVE", "approve", ""), ("approve", "approve", ""),
    ("CHANGES: add regions", "changes", "add regions"),
    ("please use quarters", "changes", "please use quarters"),   # free text is never an approval
    ("CHANGES:", "changes", "CHANGES:"),
    ("CANCEL", "cancel", ""), ("", "cancel", ""),
])
def test_parse_human_decision(text, kind, fb):
    d = parse_human_decision(text)
    assert d.kind == kind and d.feedback == fb


async def test_user_proxy_is_real_autogen_agent_without_terminal_input():
    gate = HumanGate()
    proxy = create_user_proxy(gate)
    assert isinstance(proxy, UserProxyAgent) and proxy.name == "UserProxy"
    from autogen_agentchat.messages import TextMessage
    fut = asyncio.ensure_future(proxy.on_messages([TextMessage(content="ok?", source="DataPilot")],
                                                  CancellationToken()))
    await asyncio.sleep(0.02)
    gate.approve()
    resp = await asyncio.wait_for(fut, 2)
    assert resp.chat_message.source == "UserProxy" and resp.chat_message.to_text() == "APPROVE"


def test_message_templates():
    fa = FinalAnswer(direct_answer="Revenue fell.", key_findings=["Electronics -32%"])
    assert "Revenue fell." in approval_request_message("Why?", fa) and "- Electronics -32%" in \
        approval_request_message("Why?", fa)
    assert "HUMAN CHANGE REQUEST" in change_request_message("Why?", "add regions")
    fu = follow_up_message("Top products?", [("Why?", "Revenue fell.")])
    assert "FOLLOW-UP QUESTION" in fu and "Top products?" in fu and "Revenue fell." in fu
    assert "NEW full analysis plan" in fu


def test_reset_turn_order_handles_nested_state():
    state = {"agent_states": {"RoundRobinGroupChatManager": {"next_speaker_index": 2},
                              "CodingTeam": {"agent_state": {"agent_states": {
                                  "RoundRobinGroupChatManager": {"next_speaker_index": 1}}}}}}
    reset_turn_order(state)
    assert state["agent_states"]["RoundRobinGroupChatManager"]["next_speaker_index"] == 0
    assert state["agent_states"]["CodingTeam"]["agent_state"]["agent_states"][
        "RoundRobinGroupChatManager"]["next_speaker_index"] == 0


# ============================================================================= approval flow (offline)
async def test_human_approves(session):
    gate = HumanGate()
    eng = AnalysisEngine(session, model_client=ReplayChatCompletionClient([PLAN, _py(REFERENCE), APPROVE]),
                         sandbox=EvidenceSandbox(), gate=gate)
    run = await _ask(eng, session.start_run("Why did revenue decline?"), gate, ["approve"])
    assert run.status == "approved" and run.human_decision == "approved" and run.reviewer_approved
    assert "Approved by the Reviewer and by you" == run.stop_reason
    ups = [e.summary for e in run.events if e.agent == "UserProxy"]
    assert ups == ["Waiting for your approval", "Human approved the analysis"]


async def test_human_change_request_resumes_same_team(session):
    gate = HumanGate()
    client = RecordingReplay([PLAN, _py(REFERENCE), APPROVE,
                              PLAN_UPDATE, _py(REFERENCE + "\n# by region", "added regional breakdown"), APPROVE])
    sb = EvidenceSandbox()
    eng = AnalysisEngine(session, model_client=client, sandbox=sb, gate=gate)
    run = await _ask(eng, session.start_run("Why did revenue decline?"), gate,
                     ["Also break the decline down by region", "approve"])
    assert run.status == "approved" and [r.approved for r in run.reviews] == [True, True]
    agent_jobs = [j for j in sb.jobs if j.job_dir.name != "reproducibility_check"]
    assert len(run.code_versions) == 2 and len(agent_jobs) == 2
    assert sb.jobs[-1].job_dir.name == "reproducibility_check"      # re-run after the human approved
    assert run.human_feedback == "Also break the decline down by region"
    assert any(e.summary.startswith("Human requested changes: Also break") for e in run.events)
    # The human's request really entered the AutoGen conversation as a UserProxy message:
    planner_update_call = client.calls[3]
    assert any(c.startswith("UserProxy: HUMAN CHANGE REQUEST") for c in planner_update_call)


async def test_human_cancel_stops(session):
    gate = HumanGate()
    eng = AnalysisEngine(session, model_client=ReplayChatCompletionClient([PLAN, _py(REFERENCE), APPROVE]),
                         sandbox=EvidenceSandbox(), gate=gate)
    run = await _ask(eng, session.start_run("Q"), gate, ["cancel"])
    assert run.status == "stopped" and run.human_decision is None and "Cancelled" in run.stop_reason


async def test_gate_never_opens_without_reviewer_approval(session):
    gate = HumanGate()
    replies = [PLAN] + [_py(REFERENCE), FEEDBACK, PLAN_UPDATE] * 6
    eng = AnalysisEngine(session, model_client=ReplayChatCompletionClient(replies), sandbox=EvidenceSandbox(),
                         gate=gate)
    run = await eng.ask(session.start_run("Q"))   # no human driver: must not block
    assert run.status == "stopped" and not run.reviewer_approved and run.human_decision is None


async def test_revision_that_is_not_reapproved_is_not_approved(session):
    """Approved once, human asks for changes, the revision never gets re-approved -> NOT approved."""
    gate = HumanGate()
    replies = [PLAN, _py(REFERENCE), APPROVE] + [PLAN_UPDATE, _py(REFERENCE), FEEDBACK] * 6
    eng = AnalysisEngine(session, model_client=ReplayChatCompletionClient(replies), sandbox=EvidenceSandbox(),
                         gate=gate)
    run = await _ask(eng, session.start_run("Q"), gate, ["Use quarters instead of months"])
    assert run.status == "stopped" and run.final_answer is None
    assert run.human_decision == "changes_requested" and "NOT approved" in run.stop_reason


async def test_max_change_rounds(session):
    gate = HumanGate()
    replies = [PLAN, _py(REFERENCE), APPROVE] + [PLAN_UPDATE, _py(REFERENCE), APPROVE] * 4
    eng = AnalysisEngine(session, model_client=ReplayChatCompletionClient(replies), sandbox=EvidenceSandbox(),
                         gate=gate)
    run = await _ask(eng, session.start_run("Q"), gate, ["a", "b", "c", "d"])
    assert run.status == "stopped" and "3 change requests" in run.stop_reason


# ============================================================================= follow-up questions (offline)
async def test_follow_up_reuses_team_and_starts_with_planner(session):
    gate = HumanGate()
    # Run 1 ends at the message cap in the MIDDLE of the Coder<->Executor loop (next speaker would be
    # Executor/Reviewer). The follow-up must still start with the Planner.
    session.settings = Settings(_env_file=None, output_dir=session.settings.output_dir,
                                max_agent_messages=5, max_execution_attempts=10)
    client = RecordingReplay([PLAN, _py(BUGGY), _py(BUGGY),
                              FOLLOW_PLAN, _py(REFERENCE)])
    sb = ScriptedSandbox([FAIL, FAIL, FAIL])
    eng = AnalysisEngine(session, settings=session.settings, model_client=client, sandbox=sb, gate=gate,
                         include_reviewer=False)
    run1 = await eng.ask(session.start_run("Why did revenue decline?"))
    assert run1.status == "stopped"
    team_before = eng.team

    sb.results = [__import__("tests.test_workflow", fromlist=["OK"]).OK]
    run2 = await eng.ask(session.start_run("Which region sells the most?"))
    assert eng.team is team_before                         # same AutoGen team, same conversation
    assert run2.events[0].summary == "Follow-up question sent to the same agent team"
    first_agent = next(e.agent for e in run2.events if e.agent not in ("UserProxy", "System"))
    assert first_agent == "Planner"
    assert run2.plan.startswith("ANALYSIS PLAN") and "region" in run2.plan
    # Planner's call for the follow-up still sees the original task (dataset profile) - bounded memory head:
    follow_call = client.calls[3]
    assert any("USER QUESTION:" in c for c in follow_call)
    assert any(c.startswith("UserProxy: FOLLOW-UP QUESTION") for c in follow_call)
    # Separate outputs per question, dataset never re-uploaded:
    assert session.run_dir(run1) != session.run_dir(run2)
    assert len(list((session.session_dir / "input").iterdir())) == 1


async def test_follow_up_includes_previous_answers(session):
    gate = HumanGate()
    client = RecordingReplay([PLAN, _py(REFERENCE), APPROVE, FOLLOW_PLAN, _py(REFERENCE), APPROVE])
    eng = AnalysisEngine(session, model_client=client, sandbox=EvidenceSandbox(), gate=gate)
    await _ask(eng, session.start_run("Why did revenue decline?"), gate, ["approve"])
    run2 = await _ask(eng, session.start_run("And by region?"), gate, ["approve"])
    assert run2.status == "approved"
    assert "Revenue fell from $420,635.23" in run2.events[0].content   # earlier approved answer as context


# ============================================================================= live (real LLM + Docker)
@pytest.mark.llm
@pytest.mark.docker
async def test_live_change_request_and_follow_up(tmp_path, sample_csv_path, docker_sandbox_factory):
    get_settings.cache_clear()
    real = get_settings()
    if real.openai_api_key is None:
        pytest.skip("OPENAI_API_KEY not configured")
    s = real.model_copy(update={"output_dir": tmp_path})
    sess = get_session({}, s)
    sess.load_dataset(sample_csv_path.read_bytes(), "sales_2026.csv")
    gate = HumanGate()
    eng = AnalysisEngine(sess, settings=s, sandbox=docker_sandbox_factory(), gate=gate)
    try:
        run1 = await _ask(eng, sess.start_run("Why did revenue decline in September compared to August?"), gate,
                          ["Also show how much each region contributed to the decline, in USD.", "approve"])
        for e in run1.events:
            print(f"[run1][{e.agent}] {e.summary}")
        if run1.status != "approved":
            pytest.fail(f"run1 not approved: {run1.status} {run1.stop_reason} {run1.error}")
        assert run1.human_feedback.startswith("Also show how much each region")
        assert len([r for r in run1.reviews if r.approved]) >= 2

        run2 = await _ask(eng, sess.start_run("Which 3 products had the highest revenue in October 2026?"),
                          gate, ["approve"])
        for e in run2.events:
            print(f"[run2][{e.agent}] {e.summary}")
        print("run2 answer:", run2.final_answer)
        for r in (run1, run2):
            for e in r.events:
                if e.agent == "Reviewer":
                    print("REVIEWER RAW >>>", e.content[-700:].replace("\n", " | "))
        import json as _json0
        (tmp_path / "phase9_live_transcript.json").write_text(
            _json0.dumps([run1.to_dict(), run2.to_dict()], indent=2, default=str))
        print("TRANSCRIPT:", tmp_path / "phase9_live_transcript.json")
        assert run2.status == "approved", (run2.status, run2.stop_reason, run2.error)
        # Every approved answer must be a real summary, not the "did not write a summary" fallback:
        assert run2.final_answer.metrics and run1.final_answer.metrics
        assert next(e.agent for e in run2.events if e.agent not in ("UserProxy", "System")) == "Planner"
        assert run2.ungrounded_numbers == []
        import json as _json
        dump = tmp_path / "phase9_live_transcript.json"
        dump.write_text(_json.dumps([run1.to_dict(), run2.to_dict()], indent=2, default=str))
        print("TRANSCRIPT:", dump)
        print(f"tokens run1 {run1.prompt_tokens}+{run1.completion_tokens}, "
              f"run2 {run2.prompt_tokens}+{run2.completion_tokens}")
    finally:
        await eng.close()


async def test_missing_final_answer_is_repaired_by_asking_reviewer(session):
    gate = HumanGate()
    json_only = "FINAL ANSWER:\n" + APPROVE.split("FINAL ANSWER:\n", 1)[1]
    client = RecordingReplay([PLAN, _py(REFERENCE), "REVIEW NOTES:\n1. ok: PASS\nVERDICT: APPROVED", json_only])
    eng = AnalysisEngine(session, model_client=client, sandbox=EvidenceSandbox(), gate=gate)
    run = await _ask(eng, session.start_run("Why did revenue decline?"), gate, ["approve"])
    assert run.status == "approved"
    assert run.final_answer.direct_answer.startswith("Revenue fell") and run.final_answer.metrics
    assert any(e.summary == "Final answer provided on request" for e in run.events)
    assert client.calls[-1][-1].startswith("DataPilot: You approved the analysis but did not include")


async def test_empty_reviewer_metrics_filled_from_results(session):
    gate = HumanGate()
    no_metrics = APPROVE.replace('"metrics": [{"label": "September revenue", "value": "$339,699.53", '
                                 '"delta": "-19.24%"}]', '"metrics": []')
    assert no_metrics != APPROVE
    eng = AnalysisEngine(session, model_client=ReplayChatCompletionClient([PLAN, _py(REFERENCE), no_metrics]),
                         sandbox=EvidenceSandbox(), gate=gate)
    run = await _ask(eng, session.start_run("Q"), gate, ["approve"])
    assert run.final_answer.metrics == [{"label": "Revenue usd 2026 08", "value": "420,635.23"},
                                        {"label": "Revenue usd 2026 09", "value": "339,699.53"}]
