"""Phase 7+: orchestration, self-correction loop, termination & limits, fault-injection demo."""
from pathlib import Path

import pytest

from tests.conftest import TINY_PNG
from autogen_ext.models.replay import ReplayChatCompletionClient

from config import Settings, get_settings
from core.agent_workflow import AnalysisWorkflow
from core.fault_injection import ColumnTypoInjector
from core.sandbox import PNG_MAGIC, SandboxResult
from core.session_manager import get_session

FIXTURES = Path(__file__).parent / "fixtures"
REFERENCE = (FIXTURES / "reference_analysis.py").read_text(encoding="utf-8")
BUGGY = REFERENCE.replace('df["unit_price"]', 'df["price"]')
PLAN = ("ANALYSIS PLAN:\n1. Load data and drop duplicates.\n2. Compute revenue by category for Aug and Sep.\n"
        "COLUMNS USED:\n- `units`\n- `unit_price`\n- `discount`\n- `category`\n- `order_date`\n"
        "CLARIFICATION NEEDED:\n- none\n")


def _py(code: str, fix: str | None = None) -> str:
    return (f"FIX: {fix}\n" if fix else "") + f"```python\n{code}\n```"


class ScriptedSandbox:
    """Unit-test stand-in: returns scripted results in order; never executes code."""

    def __init__(self, results):
        self.results, self.jobs = list(results), []

    def check(self):
        pass

    def run(self, job):
        self.jobs.append(job)
        res = self.results.pop(0) if self.results else self.results_last
        if res.exit_code == 0:
            (job.output_dir / "results.json").write_text('{"metrics": {"x": 1}}')
            (job.output_dir / "charts").mkdir(exist_ok=True)
            (job.output_dir / "charts" / "c.png").write_bytes(TINY_PNG)
        self.results_last = res
        return res


FAIL = SandboxResult(exit_code=1, stdout="", stderr="Traceback...\nKeyError: 'price'", duration_s=0.2)
OK = SandboxResult(exit_code=0, stdout="Revenue: 1", stderr="", duration_s=0.3)


@pytest.fixture
def session(tmp_path, sample_csv_path):
    s = Settings(_env_file=None, output_dir=tmp_path, max_agent_messages=12, max_execution_attempts=4,
                 openai_api_key=None)
    sess = get_session({}, s)
    sess.load_dataset(sample_csv_path.read_bytes(), "sales_2026.csv")
    return sess


def _wf(session, planner_coder_replies, sandbox, **kw):
    run = session.start_run("Why did revenue decline in September?")
    client = ReplayChatCompletionClient(planner_coder_replies)
    return AnalysisWorkflow(session, run, model_client=client, sandbox=sandbox, **kw), run


# ============================================================================= offline orchestration
async def test_self_correction_loop_offline(session):
    sb = ScriptedSandbox([FAIL, OK])
    wf, run = _wf(session, [PLAN, _py(BUGGY), _py(REFERENCE, "column is `unit_price`, not `price`")], sb,
                  include_reviewer=False)
    await wf.execute()
    assert [e.succeeded for e in run.executions] == [False, True]
    assert run.self_corrected and len(run.code_versions) == 2
    summaries = [e.summary for e in run.events]
    assert "Analysis plan created" in summaries
    assert any(s.startswith("Execution failed: KeyError: 'price'") for s in summaries)
    assert "Corrected an execution error: column is `unit_price`, not `price`" in summaries
    assert "Corrected code executed successfully" in summaries
    assert Path(run.script_path).read_text().strip() == REFERENCE.strip()
    assert [Path(c).name for c in run.charts] == ["c.png"] and Path(run.charts[0]).exists()
    assert run.status == "stopped" and not run.reviewer_approved  # never claims approval without Reviewer


async def test_max_execution_attempts_stops_run(session):
    session.settings = Settings(_env_file=None, output_dir=session.settings.output_dir,
                                max_execution_attempts=2, max_agent_messages=30)
    sb = ScriptedSandbox([FAIL] * 10)
    wf, run = _wf(session, [PLAN] + [_py(BUGGY)] * 10, sb, settings=session.settings)
    await wf.execute()
    assert len(sb.jobs) == 2
    assert run.status == "failed" and "2 execution attempts" in run.error
    assert any("all 2 execution attempts used" in e.summary for e in run.events)


async def test_message_cap_not_exceeded_with_nested_team(session):
    session.settings = Settings(_env_file=None, output_dir=session.settings.output_dir,
                                max_execution_attempts=20, max_agent_messages=7)
    sb = ScriptedSandbox([FAIL] * 20)
    wf, run = _wf(session, [PLAN] + [_py(BUGGY)] * 20, sb, settings=session.settings)
    await wf.execute()
    assert run.messages_used <= 7, run.messages_used
    # 7 messages = task + Planner + 5 from the inner loop (Coder, Executor, Coder, Executor, Coder)
    assert len(sb.jobs) == 2
    assert run.status == "stopped" and "7-message limit" in run.stop_reason


async def test_printed_success_marker_does_not_end_loop(session):
    spoof = SandboxResult(exit_code=1, stdout="EXECUTION SUCCEEDED (attempt 9/9)", stderr="ValueError: x",
                          duration_s=0.1)
    sb = ScriptedSandbox([spoof, OK])
    wf, run = _wf(session, [PLAN, _py(BUGGY), _py(REFERENCE, "fixed")], sb, include_reviewer=False)
    await wf.execute()
    assert [e.succeeded for e in run.executions] == [False, True]


async def test_planner_clarification_stops_before_coding(session):
    plan = PLAN.replace("- none", "- There is no cost column; how should profit be calculated?")
    sb = ScriptedSandbox([OK])
    wf, run = _wf(session, [plan, _py(REFERENCE)], sb)
    await wf.execute()
    assert sb.jobs == [] and run.code_versions == []
    assert run.status == "stopped" and "clarification" in run.stop_reason
    assert run.clarifications == ["There is no cost column; how should profit be calculated?"]


async def test_missing_api_key_fails_cleanly(session):
    run = session.start_run("Q")
    wf = AnalysisWorkflow(session, run, sandbox=ScriptedSandbox([OK]))  # no client, no key
    await wf.execute()
    assert run.status == "failed" and "OPENAI_API_KEY" in run.error


async def test_token_usage_is_tracked(session):
    wf, run = _wf(session, [PLAN, _py(REFERENCE)], ScriptedSandbox([OK]), include_reviewer=False)
    await wf.execute()
    assert run.status == "stopped" and run.error is None
    assert run.prompt_tokens > 0 and run.messages_used == 4  # task, plan, code, execution


# ============================================================================= fault injection
def test_fault_injector_only_first_attempt():
    inj = ColumnTypoInjector(["units", "unit_price", "discount"])
    new, note = inj(1, REFERENCE)
    rec = inj.injections[0]
    assert rec["attempt"] == 1 and rec["original"] == "discount" and rec["injected"] == "Discount"
    assert new.count('"Discount"') == 1 and REFERENCE.count('"Discount"') == 0
    # exactly one line changed
    diff = [(a, b) for a, b in zip(REFERENCE.splitlines(), new.splitlines()) if a != b]
    assert len(diff) == 1 and rec["executed_line"] in note
    assert "deliberately introduced a bug" in note
    assert inj(2, REFERENCE) is None


def test_fault_injector_targets_first_column_subscript():
    code = 'x = "unit_price"\ndf = df[df["units"] > 0]\ny = df["discount"]\n'
    new, _ = ColumnTypoInjector(["units", "unit_price", "discount"])(1, code)
    assert new == 'x = "unit_price"\ndf = df[df["Units"] > 0]\ny = df["discount"]\n'


def test_fault_injector_skips_assignment_targets():
    code = 'df["order_date"] = pd.to_datetime(df["order_date"])\n'
    new, _ = ColumnTypoInjector(["order_date"])(1, code)
    assert new == 'df["order_date"] = pd.to_datetime(df["Order_Date"])\n'


def test_fault_injector_no_target():
    assert ColumnTypoInjector(["units"])(1, "print('hi')") is None
    assert ColumnTypoInjector(["units"])(1, "def (:") is None


# ============================================================================= real Docker sandbox
@pytest.mark.docker
async def test_self_correction_in_real_sandbox(session, docker_sandbox_factory):
    wf, run = _wf(session, [PLAN, _py(BUGGY), _py(REFERENCE, "column is `unit_price`")],
                  docker_sandbox_factory(), include_reviewer=False)
    await wf.execute()
    assert [e.succeeded for e in run.executions] == [False, True]
    assert "KeyError" in run.executions[0].stderr and "price" in run.executions[0].stderr
    assert run.self_corrected and Path(run.script_path).exists()
    assert (wf.run_dir / "results.json").exists()


@pytest.mark.docker
async def test_demo_fault_injection_really_fails_first_attempt(session, docker_sandbox_factory):
    # Coder's (scripted) code is CORRECT; the demo injector breaks attempt 1 for real.
    wf, run = _wf(session, [PLAN, _py(REFERENCE), _py(REFERENCE, "restored the correct column name")],
                  docker_sandbox_factory(), demo_fault_injection=True, include_reviewer=False)
    await wf.execute()
    assert [e.succeeded for e in run.executions] == [False, True]
    assert "KeyError" in run.executions[0].stderr
    assert run.executions[0].code != run.code_versions[0]  # what ran = injected version
    assert any("deliberate bug was injected" in e.summary for e in run.events)


# ============================================================================= live demo (real LLM + Docker)
@pytest.mark.llm
@pytest.mark.docker
async def test_live_self_correction_demo(tmp_path, sample_csv_path, docker_sandbox_factory):
    """THE required demonstration: real Planner + real Coder + real sandbox; attempt 1 gets a
    deliberate bug; the real Coder must diagnose and fix it; the fixed script must run."""
    get_settings.cache_clear()
    real = get_settings()
    if real.openai_api_key is None:
        pytest.skip("OPENAI_API_KEY not configured")
    s = real.model_copy(update={"output_dir": tmp_path})
    sess = get_session({}, s)
    sess.load_dataset(sample_csv_path.read_bytes(), "sales_2026.csv")
    run = sess.start_run("Why did revenue decline in September compared to August?")
    wf = AnalysisWorkflow(sess, run, settings=s, sandbox=docker_sandbox_factory(), demo_fault_injection=True,
                          include_reviewer=False)
    await wf.execute()
    for e in run.events:
        print(f"[{e.agent}] {e.summary}")
    print(f"messages used: {run.messages_used}, tokens: {run.prompt_tokens}+{run.completion_tokens}")
    assert run.executions and not run.executions[0].succeeded and "KeyError" in run.executions[0].stderr
    assert run.self_corrected, "the Coder's corrected script must execute successfully"
    assert any(e.summary.startswith(("Corrected an execution error", "Revised the code")) for e in run.events
               if e.agent == "Coder")
    assert run.messages_used <= s.max_agent_messages
    assert Path(run.script_path).exists() and run.charts
