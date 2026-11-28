"""Phase 8: Reviewer agent - verdict parsing, answer grounding, automated checks, live review."""
from pathlib import Path

import pandas as pd
import pytest
from autogen_ext.models.replay import ReplayChatCompletionClient

from agents.prompting import build_task_message, load_prompt
from agents.reviewer import check_grounding, create_reviewer, parse_review
from core.data_profiler import profile_dataframe
from core.models import FinalAnswer
from core.review_checks import has_failures, run_checks
from tests.test_agents import GOOD_PLAN, _live_client

REFERENCE_CODE = (Path(__file__).parent / "fixtures" / "reference_analysis.py").read_text(encoding="utf-8")

APPROVE = """APPROVED
FINAL ANSWER:
```json
{"direct_answer": "Revenue fell from $420,635.23 in August to $339,699.53 in September (-19.24%).",
 "key_findings": ["Electronics fell by $68,785.69 (-32.42%)."],
 "metrics": [{"label": "September revenue", "value": "$339,699.53", "delta": "-19.24%"}],
 "methodology": "Revenue = units x unit price x (1 - discount); 10 duplicates removed.",
 "suggested_questions": ["Which products drove the Electronics decline?"]}
```"""
EVIDENCE = ("Revenue Aug: 420,635.23\nRevenue Sep: 339,699.53\nChange: -19.24%\n"
            '{"metrics": {"electronics_change_usd": -68785.69, "electronics_pct": -32.42, "duplicates": 10}}')


@pytest.fixture(scope="module")
def profile():
    from tests.conftest import SAMPLE_CSV
    return profile_dataframe(pd.read_csv(SAMPLE_CSV), "sales_2026.csv")


# ----------------------------------------------------------------------------- prompt / construction
def test_reviewer_prompt_contract():
    p = load_prompt("reviewer_prompt")
    for must in ("Successful execution is NOT a reason to approve", "[FAIL]", "VERDICT: APPROVED",
                 "VERDICT: FEEDBACK", "QUOTE the exact line", "Every number MUST be copied", "CHART METADATA"):
        assert must in p, must
    assert create_reviewer(ReplayChatCompletionClient(["x"])).name == "Reviewer"


# ----------------------------------------------------------------------------- verdict parsing
@pytest.mark.parametrize("first", ["APPROVED", "**APPROVED**", "APPROVED:", "## APPROVED"])
def test_parse_review_approved(first):
    v = parse_review(APPROVE.replace("APPROVED", first, 1))
    assert v.approved and v.final_answer.direct_answer.startswith("Revenue fell")
    assert v.final_answer.metrics[0] == {"label": "September revenue", "value": "$339,699.53", "delta": "-19.24%"}
    assert v.final_answer.suggested_questions


@pytest.mark.parametrize("text", [
    "FEEDBACK:\n- The y-axis label lacks units.\n- Discount was ignored in revenue.",
    "NOT APPROVED. FEEDBACK:\n- wrong column",
    "The analysis is APPROVED in principle but FEEDBACK: fix labels",
    "",
])
def test_parse_review_rejections(text):
    assert not parse_review(text).approved


def test_parse_review_feedback_bullets():
    v = parse_review("**FEEDBACK:**\n1. Use `unit_price`.\n2. Add units to the y-axis.")
    assert v.bullets == ["Use `unit_price`.", "Add units to the y-axis."]


def test_parse_review_approved_without_valid_json():
    assert parse_review("APPROVED\nLooks good.").answer_error
    assert "direct_answer" in parse_review('APPROVED\n```json\n{"key_findings": []}\n```').answer_error


# ----------------------------------------------------------------------------- grounding
def test_grounding_accepts_copied_numbers():
    assert check_grounding(parse_review(APPROVE).final_answer, EVIDENCE) == []


@pytest.mark.parametrize("claim,grounded", [
    ("$420.6k", True),          # scaled form of 420,635.23
    ("-32.4%", True),           # same value at lower precision
    ("$339,700.00", False),     # false precision: not what the output says
    ("$500,000", False),        # invented
    ("-25.00%", False),         # invented
    ("top 5 products", True),   # small counts are not results
    ("in 2026", True),          # years ignored
])
def test_grounding_detection(claim, grounded):
    fa = FinalAnswer(direct_answer=f"Result: {claim}.")
    assert (check_grounding(fa, EVIDENCE) == []) is grounded


# ----------------------------------------------------------------------------- automated checks
def _png(tmp_path, name):
    p = tmp_path / name
    p.write_bytes(b"\x89PNG\r\n\x1a\n")
    return p


def _meta(file, title="Revenue by Month", x="Month", y="Revenue (USD)"):
    return {"file": file, "suptitle": "", "axes": [{"title": title, "xlabel": x, "ylabel": y, "has_data": True}]}


def test_checks_pass_on_good_output(tmp_path):
    res = {"metrics": {"rev": 1.5}, "tables": {"t": [{"a": 1}]}, "data_quality": {},
           "charts": [{"file": "charts/a.png"}]}
    checks = run_checks(res, [_png(tmp_path, "a.png")], [_meta("a.png")])
    assert not has_failures(checks) and all(c.status == "PASS" for c in checks)


@pytest.mark.parametrize("meta,expect", [
    (_meta("a.png", title=""), "no title"),
    (_meta("a.png", y=""), "missing y-axis label"),
    (_meta("a.png", x=""), "missing x-axis label"),
])
def test_checks_fail_on_missing_chart_labels(tmp_path, meta, expect):
    checks = run_checks({"metrics": {"r": 1}, "data_quality": {}}, [_png(tmp_path, "a.png")], [meta])
    assert has_failures(checks) and any(expect in c.message for c in checks)


def test_checks_warn_on_missing_units(tmp_path):
    checks = run_checks({"metrics": {"r": 1}, "data_quality": {}}, [_png(tmp_path, "a.png")],
                        [_meta("a.png", x="Category", y="Revenue")])
    assert not has_failures(checks) and any(c.status == "WARN" and "unit" in c.message for c in checks)


def test_checks_fail_on_nan_and_missing_chart():
    res = {"metrics": {"r": float("nan")}, "charts": [{"file": "charts/ghost.png"}]}
    msgs = [c.message for c in run_checks(res, [], []) if c.status == "FAIL"]
    assert any("NaN" in m for m in msgs) and any("ghost.png" in m for m in msgs)


def test_checks_fail_without_metrics():
    assert has_failures(run_checks({"tables": {}}, [], []))


# ----------------------------------------------------------------------------- real sandbox evidence
@pytest.fixture
def executed_report(tmp_path, dataset_dir, docker_sandbox_factory):
    """Runs a script in the REAL sandbox and returns the Executor's report text."""
    from autogen_core import CancellationToken
    from autogen_core.code_executor import CodeBlock
    from agents.executor import SandboxCodeExecutor

    async def run(code):
        ex = SandboxCodeExecutor(docker_sandbox_factory(), dataset_dir, tmp_path / "run", max_attempts=3)
        res = await ex.execute_code_blocks([CodeBlock(code=code, language="python")], CancellationToken())
        assert res.exit_code == 0, res.output
        return res.output
    return run


@pytest.mark.docker
async def test_executor_report_contains_chart_metadata_and_checks(executed_report):
    report = await executed_report(REFERENCE_CODE)
    assert "CHART METADATA" in report and "y='Revenue (USD)'" in report
    assert "AUTOMATED CHECKS:" in report and "[FAIL]" not in report


@pytest.mark.docker
async def test_left_aligned_title_is_detected(executed_report):
    """The house style puts titles on the left; metadata must still see them (regression test)."""
    code = REFERENCE_CODE.replace('ax.set_title("Revenue by Category: August vs September 2026")',
                                  'ax.set_title("Revenue by Category: August vs September 2026", loc="left")')
    assert code != REFERENCE_CODE
    report = await executed_report(code)
    assert "title='Revenue by Category: August vs September 2026'" in report and "no title" not in report
    assert "findfont" not in report


@pytest.mark.docker
async def test_executor_report_flags_unlabelled_chart(executed_report):
    report = await executed_report(REFERENCE_CODE.replace('ax.set_ylabel("Revenue (USD)")\n', ""))
    assert "[FAIL] category_trend.png: missing y-axis label" in report


# ----------------------------------------------------------------------------- live Reviewer
async def _review_live(profile, code, report):
    from autogen_agentchat.messages import TextMessage
    from autogen_core import CancellationToken
    client = _live_client()
    try:
        reviewer = create_reviewer(client)
        msgs = [TextMessage(content=build_task_message(
                    "Why did revenue decline in September compared to August?", profile), source="user"),
                TextMessage(content=GOOD_PLAN, source="Planner"),
                TextMessage(content=f"```python\n{code}\n```", source="Coder"),
                TextMessage(content=report, source="Executor")]
        resp = await reviewer.on_messages(msgs, CancellationToken())
    finally:
        await client.close()
    text = resp.chat_message.to_text()
    print(text)
    return parse_review(text)


@pytest.mark.llm
@pytest.mark.docker
async def test_reviewer_live_approves_correct_analysis(profile, executed_report):
    report = await executed_report(REFERENCE_CODE)
    verdict = await _review_live(profile, REFERENCE_CODE, report)
    assert verdict.approved, verdict.feedback
    assert verdict.final_answer and verdict.final_answer.metrics
    assert check_grounding(verdict.final_answer, report) == []


@pytest.mark.llm
@pytest.mark.docker
async def test_reviewer_live_rejects_wrong_revenue_formula(profile, executed_report):
    """Runs fine, charts labelled - but revenue ignores the discount. Must be rejected."""
    flawed = REFERENCE_CODE.replace('df["units"] * df["unit_price"] * (1 - df["discount"])',
                                    'df["units"] * df["unit_price"]')
    assert flawed != REFERENCE_CODE
    verdict = await _review_live(profile, flawed, await executed_report(flawed))
    assert not verdict.approved
    assert "discount" in verdict.feedback.lower()


# ----------------------------------------------------------------------------- structured verdict format
NOTES = ("REVIEW NOTES:\n1. Question answered: PASS - yes\n2. Formula & columns: PASS - "
         "`df['revenue'] = df['units'] * df['unit_price'] * (1 - df['discount'])`\n3. Data quality: PASS\n")


def test_verdict_line_approved():
    v = parse_review(NOTES + "VERDICT: APPROVED\n" + APPROVE.split("\n", 1)[1])
    assert v.approved and v.final_answer.metrics


def test_verdict_line_feedback_with_bullets():
    v = parse_review(NOTES.replace("2. Formula & columns: PASS", "2. Formula & columns: FAIL")
                     + "VERDICT: FEEDBACK\n- Apply the discount in the revenue formula.")
    assert not v.approved and v.bullets == ["Apply the discount in the revenue formula."]


def test_verdict_feedback_without_bullets_uses_failed_notes():
    v = parse_review("REVIEW NOTES:\n2. Formula & columns: FAIL - discount ignored\nVERDICT: FEEDBACK")
    assert not v.approved and "discount ignored" in v.feedback


def test_grounding_accepts_exact_difference_of_two_outputs():
    fa = FinalAnswer(direct_answer="Revenue fell by $80,935.70.")
    assert check_grounding(fa, EVIDENCE) == []          # 420,635.23 - 339,699.53
    assert check_grounding(FinalAnswer(direct_answer="fell by $80,935.71"), EVIDENCE) == ["$80,935.71"]


# ----------------------------------------------------------------------------- revenue rule check
from core.review_checks import check_revenue_rule  # noqa: E402

COLS = ["units", "unit_price", "discount"]


def test_revenue_rule_passes_reference():
    assert check_revenue_rule(REFERENCE_CODE, COLS).status == "PASS"


def test_revenue_rule_fails_when_discount_never_read():
    code = 'import pandas as pd\ndf = pd.read_csv("/data/x.csv")\ndf["revenue"] = df["units"] * df["unit_price"]\n'
    c = check_revenue_rule(code, COLS)
    assert c.status == "FAIL" and "`discount`" in c.message


def test_revenue_rule_accepts_attribute_access_and_skips_non_revenue_code():
    assert check_revenue_rule("df['revenue'] = df.units * df.unit_price * (1 - df.discount)", COLS).status == "PASS"
    assert check_revenue_rule("x = df.groupby('region')['units'].sum()", COLS) is None


@pytest.mark.parametrize("line,approved", [
    ("VERDICT: APPROVED - all eight checks pass", True),
    ("**VERDICT:** APPROVED.", True),
    ("Verdict: FEEDBACK (see below)", False),
    ("VERDICT: NOT APPROVED", False),
])
def test_verdict_line_with_trailing_text(line, approved):
    assert parse_review(NOTES + line + "\n" + APPROVE.split("\n", 1)[1]).approved is approved


def test_grounding_accepts_fraction_shown_as_percent():
    ev = '{"metrics": {"avg_discount_aug": 0.0595, "avg_discount_sep": 0.0646}}'
    assert check_grounding(FinalAnswer(direct_answer="Discount rose from 5.95% to 6.46%."), ev) == []
    assert check_grounding(FinalAnswer(direct_answer="Discount rose to 6.50%."), ev) == ["6.50%"]


# ----------------------------------------------------------------------------- leaked label formats (Phase 11)
@pytest.mark.parametrize("texts,leak", [
    (["%,.0f", "%,.0f"], True), (["{:,.0f}"], True), (["%.1f%%"], True), (["{x:,.2f}"], True),
    (["45,337", "143,417"], False), (["12.5%", "-19.24%"], False), (["$1,234.56"], False),
])
def test_format_leak_in_value_labels(tmp_path, texts, leak):
    meta = _meta("a.png")
    meta["axes"][0]["texts"] = texts
    checks = run_checks({"metrics": {"r": 1}, "data_quality": {}}, [_png(tmp_path, "a.png")], [meta])
    assert has_failures(checks) is leak


@pytest.mark.docker
async def test_invalid_bar_label_format_caught_in_sandbox(executed_report):
    bad = REFERENCE_CODE.replace('ax.set_xlabel("Category")',
                                 'ax.set_xlabel("Category")\nfor c in ax.containers:\n    ax.bar_label(c, fmt="%,.0f")')
    good = bad.replace('fmt="%,.0f"', 'fmt="{:,.0f}"')
    assert "[FAIL] category_trend.png: value labels show an unformatted pattern" in await executed_report(bad)
    report = await executed_report(good)
    assert "[FAIL]" not in report
