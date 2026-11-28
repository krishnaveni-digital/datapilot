"""Phase 8: full team with Reviewer - approval, feedback loop, guards, message cap, live end-to-end."""
import json
from pathlib import Path

import pytest

from tests.conftest import TINY_PNG
from autogen_ext.models.replay import ReplayChatCompletionClient

from config import Settings, get_settings
from core.agent_workflow import AnalysisWorkflow
from core.sandbox import PNG_MAGIC, SandboxResult
from core.session_manager import get_session
from tests.test_reviewer import APPROVE
from tests.test_workflow import PLAN, REFERENCE, _py

STDOUT = "Revenue Aug: 420,635.23\nRevenue Sep: 339,699.53\nChange: -19.24%\nElectronics: -68,785.69 (-32.42%)"
RESULTS = {"metrics": {"revenue_usd_2026_08": 420635.23, "revenue_usd_2026_09": 339699.53},
           "tables": {}, "data_quality": {"duplicates_removed": 10},
           "charts": [{"file": "charts/category_trend.png", "title": "Revenue by Category"}]}
FEEDBACK = "FEEDBACK:\n- The y-axis should say 'Revenue (USD)'.\n- Also show the product breakdown."
PLAN_UPDATE = "PLAN UPDATE:\n- Add units to the y-axis label.\n- Add the product breakdown."


class EvidenceSandbox:
    """Writes realistic outputs (results.json, a PNG chart, chart metadata); never executes code."""

    def __init__(self, results=RESULTS, stdout=STDOUT, labelled=True):
        self.results, self.stdout, self.labelled, self.jobs = results, stdout, labelled, []

    def check(self):
        pass

    def run(self, job):
        self.jobs.append(job)
        out = job.output_dir
        (out / "results.json").write_text(json.dumps(self.results))
        (out / "charts").mkdir(exist_ok=True)
        (out / "charts" / "category_trend.png").write_bytes(TINY_PNG)
        meta = {"file": "category_trend.png", "suptitle": "",
                "axes": [{"title": "Revenue by Category", "xlabel": "Category",
                          "ylabel": "Revenue (USD)" if self.labelled else "", "has_data": True}]}
        (out / ".chart_meta.jsonl").write_text(json.dumps(meta) + "\n")
        return SandboxResult(exit_code=0, stdout=self.stdout, stderr="", duration_s=0.4)


@pytest.fixture
def session(tmp_path, sample_csv_path):
    s = Settings(_env_file=None, output_dir=tmp_path, max_agent_messages=12, max_execution_attempts=4)
    sess = get_session({}, s)
    sess.load_dataset(sample_csv_path.read_bytes(), "sales_2026.csv")
    return sess


def _wf(session, replies, sandbox):
    run = session.start_run("Why did revenue decline in September compared to August?")
    return AnalysisWorkflow(session, run, model_client=ReplayChatCompletionClient(replies), sandbox=sandbox), run


async def test_reviewer_approval_produces_grounded_final_answer(session):
    wf, run = _wf(session, [PLAN, _py(REFERENCE), APPROVE], EvidenceSandbox())
    await wf.execute()
    assert run.status == "awaiting_approval" and run.reviewer_approved
    assert run.final_answer.direct_answer.startswith("Revenue fell")
    assert run.ungrounded_numbers == []
    assert [e.summary for e in run.events if e.agent == "Reviewer"] == ["APPROVED"]
    assert run.messages_used == 5  # task, plan, code, execution, review
    assert (wf.run_dir / "results.json").exists() and run.script_path


async def test_reviewer_feedback_goes_back_to_coder(session):
    sb = EvidenceSandbox()
    wf, run = _wf(session, [PLAN, _py(REFERENCE), FEEDBACK, PLAN_UPDATE,
                            _py(REFERENCE + "\n# v2", "added units and product breakdown"), APPROVE], sb)
    await wf.execute()
    assert [r.approved for r in run.reviews] == [False, True]
    assert run.reviews[0].feedback.startswith("- The y-axis")
    assert len(run.code_versions) == 2 and len(sb.jobs) == 2
    summaries = [e.summary for e in run.events]
    assert "FEEDBACK: The y-axis should say 'Revenue (USD)'." in summaries
    assert "Plan updated based on feedback" in summaries
    assert "Revised the code: added units and product breakdown" in summaries
    assert run.status == "awaiting_approval" and run.messages_used == 9


async def test_ungrounded_numbers_are_flagged(session):
    invented = APPROVE.replace("$339,699.53 in September", "$350,000.00 in September")
    wf, run = _wf(session, [PLAN, _py(REFERENCE), invented], EvidenceSandbox())
    await wf.execute()
    assert run.status == "awaiting_approval"
    assert "$350,000.00" in run.ungrounded_numbers
    assert any("could not be traced" in e.summary for e in run.events)


async def test_approval_overridden_when_automated_checks_fail(session):
    wf, run = _wf(session, [PLAN, _py(REFERENCE), APPROVE], EvidenceSandbox(labelled=False))
    await wf.execute()
    assert not run.reviewer_approved and run.final_answer is None
    assert run.status == "stopped" and "NOT approved" in run.stop_reason
    assert any("overridden" in e.summary for e in run.events)


async def test_not_approved_text_is_not_an_approval(session):
    # Contains "APPROVED" (so AutoGen's TextMentionTermination stops the team) but is a rejection.
    wf, run = _wf(session, [PLAN, _py(REFERENCE), "NOT APPROVED.\nFEEDBACK:\n- wrong period"], EvidenceSandbox())
    await wf.execute()
    assert not run.reviewer_approved and run.final_answer is None
    assert run.status == "stopped" and "did not approve" in run.stop_reason


async def test_endless_feedback_stops_at_message_cap(session):
    replies = [PLAN] + [_py(REFERENCE), FEEDBACK, PLAN_UPDATE] * 6
    wf, run = _wf(session, replies, EvidenceSandbox())
    await wf.execute()
    assert run.messages_used <= 12
    assert not run.reviewer_approved and run.status == "stopped"
    assert "12-message limit" in run.stop_reason and "NOT approved" in run.stop_reason


# ----------------------------------------------------------------------------- live end-to-end
@pytest.mark.llm
@pytest.mark.docker
async def test_live_full_team_with_reviewer(tmp_path, sample_csv_path, docker_sandbox_factory):
    get_settings.cache_clear()
    real = get_settings()
    if real.openai_api_key is None:
        pytest.skip("OPENAI_API_KEY not configured")
    s = real.model_copy(update={"output_dir": tmp_path})
    sess = get_session({}, s)
    sess.load_dataset(sample_csv_path.read_bytes(), "sales_2026.csv")
    run = sess.start_run("Why did revenue decline in September compared to August?")
    await AnalysisWorkflow(sess, run, settings=s, sandbox=docker_sandbox_factory()).execute()
    for e in run.events:
        print(f"[{e.agent}] {e.summary}")
    print("FINAL:", run.final_answer)
    print(f"messages {run.messages_used}, tokens {run.prompt_tokens}+{run.completion_tokens}")
    assert run.messages_used <= 12
    assert run.reviews, "the Reviewer must have reviewed the output"
    if run.reviewer_approved:
        assert run.status == "awaiting_approval" and run.final_answer.metrics
        assert run.ungrounded_numbers == [], run.ungrounded_numbers
    else:
        assert run.status == "stopped" and run.final_answer is None  # never claims approval
