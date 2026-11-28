"""Phase 11: charts (house style), PDF report, metadata/ZIP outputs, analysis.py reproducibility."""
import io
import json
import zipfile
from pathlib import Path

import pytest
from autogen_ext.models.replay import ReplayChatCompletionClient
from pypdf import PdfReader

from agents.user_proxy import HumanGate
from config import Settings, get_settings
from core.agent_workflow import AnalysisEngine
from core.models import AnalysisRun, ExecutionRecord, FinalAnswer, ReviewRecord
from core.output_manager import build_outputs_zip, chart_titles, verify_reproducibility, write_metadata
from core.report_generator import generate_report
from core.review_checks import run_checks
from core.sandbox import collect_artifacts, prepare_job
from core.session_manager import get_session
from tests.conftest import TINY_PNG
from tests.test_human_approval import _ask
from tests.test_reviewer import APPROVE
from tests.test_workflow import PLAN, REFERENCE, _py
from tests.test_workflow_review import EvidenceSandbox

FIXTURES = Path(__file__).parent / "fixtures"


def _pdf_text(path: Path) -> str:
    return "\n".join(page.extract_text() or "" for page in PdfReader(str(path)).pages)


def _real_chart(path: Path) -> Path:
    """Render a real PNG on the host with matplotlib (test data only; no AI code involved)."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fig, ax = plt.subplots(figsize=(6, 3.5))
    ax.bar(["Apparel", "Electronics"], [45337.9, 143416.58])
    ax.set_title("Revenue by Category"); ax.set_xlabel("Category"); ax.set_ylabel("Revenue (USD)")
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path); plt.close(fig)
    return path


def _approved_run(run_dir: Path, *, human_approved=True, answer="Revenue fell by $80,935.70 (-19.24%).") -> AnalysisRun:
    run = AnalysisRun(question="Why did revenue decline in September (₹ & € test)?")
    chart = _real_chart(run_dir / "charts" / "category_trend.png")
    (run_dir / "scripts").mkdir(parents=True, exist_ok=True)
    (run_dir / "scripts" / "analysis.py").write_text(REFERENCE, encoding="utf-8")
    (run_dir / "results.json").write_text(json.dumps({
        "metrics": {"rev": 1}, "data_quality": {"duplicates_removed": 10, "notes": ["Missing discount treated as 0."]},
        "charts": [{"file": "charts/category_trend.png", "title": "Revenue by Category: Aug vs Sep 2026"}]}))
    run.script_path = str(run_dir / "scripts" / "analysis.py")
    run.charts = [str(chart)]
    run.executions = [ExecutionRecord(1, 1, "", "Traceback...\nKeyError: 'Order_Date'", 2.4),
                      ExecutionRecord(2, 0, "ok", "", 3.3)]
    run.add_event("Coder", "Corrected an execution error: column is order_date")
    run.reviews = [ReviewRecord(approved=True, feedback="")]
    run.final_answer = FinalAnswer(direct_answer=answer, key_findings=["Electronics fell by $68,785.69."],
                                   metrics=[{"label": "September revenue", "value": "$339,699.53", "delta": "-19.24%"}],
                                   methodology="Revenue = units x unit price x (1 - discount).",
                                   suggested_questions=["Which products?"])
    run.human_decision = "approved" if human_approved else None
    run.status = "approved" if human_approved else "awaiting_approval"
    run.reproducibility = {"identical": True, "detail": "results.json identical"}
    return run


# ============================================================================= PDF report
def test_report_contains_answer_charts_audit_and_script(tmp_path):
    run = _approved_run(tmp_path)
    pdf = generate_report(run, tmp_path, dataset_name="sales_2026.csv", n_rows=6010, n_cols=7)
    assert pdf == tmp_path / "reports" / "final_report.pdf" and pdf.read_bytes().startswith(b"%PDF")
    text = _pdf_text(pdf)
    for must in ("DataPilot – Analysis Report", "Approved by the Reviewer agent and by the business user",
                 "Revenue fell by $80,935.70", "$339,699.53", "-19.24%", "Electronics fell by $68,785.69",
                 "Revenue by Category: Aug vs Sep 2026", "Duplicates removed", "KeyError: 'Order_Date'",
                 "Self-correction: 1 automatic fix", "Reproducibility: PASS", "Appendix – analysis.py",
                 'DATA_PATH = Path("/data/sales_2026.csv")', "₹ & €", "6,010 rows"):
        assert must in text, must
    assert len(PdfReader(str(pdf)).pages) >= 2


def test_report_marks_unapproved_results(tmp_path):
    text = _pdf_text(generate_report(_approved_run(tmp_path, human_approved=False), tmp_path,
                                     dataset_name="x.csv", n_rows=1, n_cols=1))
    assert "NOT APPROVED" in text


def test_report_escapes_markup_from_llm_text(tmp_path):
    run = _approved_run(tmp_path, answer="Revenue <b>fell</b> & <font color=red>broke</font> the layout")
    text = _pdf_text(generate_report(run, tmp_path, dataset_name="x.csv", n_rows=1, n_cols=1))
    assert "<b>fell</b>" in text and "<font color=red>" in text


def test_report_requires_final_answer(tmp_path):
    with pytest.raises(ValueError):
        generate_report(AnalysisRun(question="q"), tmp_path, dataset_name="x", n_rows=1, n_cols=1)


# ============================================================================= metadata & ZIP
def test_metadata_and_zip(tmp_path):
    run = _approved_run(tmp_path)
    generate_report(run, tmp_path, dataset_name="sales.csv", n_rows=1, n_cols=1)
    meta = json.loads(write_metadata(run, tmp_path, dataset_name="sales.csv", dataset_sha256="ab" * 32).read_text())
    assert meta["question"] == run.question and meta["dataset"]["sha256"] == "ab" * 32
    assert len(meta["script_sha256"]) == 64 and (tmp_path / "agent_log.json").exists()
    (tmp_path / "attempt_1").mkdir()
    (tmp_path / "attempt_1" / "junk.txt").write_text("x")
    names = set(zipfile.ZipFile(io.BytesIO(build_outputs_zip(tmp_path))).namelist())
    assert names == {"scripts/analysis.py", "results.json", "metadata.json", "agent_log.json",
                     "reports/final_report.pdf", "charts/category_trend.png"}


def test_chart_titles_from_results(tmp_path):
    _approved_run(tmp_path)
    assert chart_titles(tmp_path) == {"category_trend.png": "Revenue by Category: Aug vs Sep 2026"}
    assert chart_titles(tmp_path / "missing") == {}


def test_dual_axis_is_a_failed_check(tmp_path):
    checks = run_checks({"metrics": {"r": 1}}, [], [], code="ax2 = ax.twinx()\n", revenue_columns=[])
    assert any(c.status == "FAIL" and "second value axis" in c.message for c in checks)


# ============================================================================= engine: finalize on approval
@pytest.fixture
def session(tmp_path, sample_csv_path):
    s = Settings(_env_file=None, output_dir=tmp_path)
    sess = get_session({}, s)
    sess.load_dataset(sample_csv_path.read_bytes(), "sales_2026.csv")
    return sess


async def test_human_approval_produces_report_and_repro_check(session):
    gate = HumanGate()
    eng = AnalysisEngine(session, model_client=ReplayChatCompletionClient([PLAN, _py(REFERENCE), APPROVE]),
                         sandbox=EvidenceSandbox(), gate=gate)
    run = await _ask(eng, session.start_run("Why did revenue decline?"), gate, ["approve"])
    run_dir = session.run_dir(run)
    assert run.status == "approved" and run.reproducibility["identical"]
    assert run.report_path == str(run_dir / "reports" / "final_report.pdf")
    assert "Approved by the Reviewer agent" in _pdf_text(Path(run.report_path))
    meta = json.loads((run_dir / "metadata.json").read_text())
    assert meta["status"] == "approved" and meta["report_path"] == run.report_path
    assert any(e.summary == "PDF report generated (reports/final_report.pdf)" for e in run.events)


async def test_no_report_without_human_approval(session):
    gate = HumanGate()
    eng = AnalysisEngine(session, model_client=ReplayChatCompletionClient([PLAN, _py(REFERENCE), APPROVE]),
                         sandbox=EvidenceSandbox(), gate=gate)
    run = await _ask(eng, session.start_run("Q"), gate, ["cancel"])
    assert run.report_path is None and not (session.run_dir(run) / "reports" / "final_report.pdf").exists()
    assert (session.run_dir(run) / "metadata.json").exists()     # the audit log is still written


# ============================================================================= real sandbox: style & reproducibility
@pytest.mark.docker
def test_house_style_applied_in_sandbox(docker_sandbox_factory, dataset_dir, tmp_path):
    code = ("import json, matplotlib\nmatplotlib.use('Agg')\nimport matplotlib.pyplot as plt\n"
            "c = matplotlib.rcParams['axes.prop_cycle'].by_key()['color']\n"
            "json.dump({'metrics': {'n': len(c)}, 'first': c[0], 'grid': matplotlib.rcParams['grid.color'],"
            " 'top': matplotlib.rcParams['axes.spines.top']}, open('/output/results.json', 'w'))\n")
    job = prepare_job(code, dataset_dir, tmp_path / "job")
    assert docker_sandbox_factory().run(job).succeeded
    r = collect_artifacts(job.output_dir).results
    assert r["first"].lower() == "#257de0" and r["metrics"]["n"] == 8 and r["top"] is False


@pytest.mark.docker
def test_reproducibility_pass_for_deterministic_script(docker_sandbox_factory, dataset_dir, tmp_path):
    sb = docker_sandbox_factory()
    first = prepare_job(REFERENCE, dataset_dir, tmp_path / "attempt_1")
    res = sb.run(first)
    assert res.succeeded
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "analysis.py").write_text(REFERENCE, encoding="utf-8")
    (tmp_path / "results.json").write_bytes((first.output_dir / "results.json").read_bytes())
    r = verify_reproducibility(sb, dataset_dir, tmp_path, res.stdout)
    assert r.identical and "printed output identical" in r.detail


@pytest.mark.docker
def test_reproducibility_fail_detected_for_nondeterministic_script(docker_sandbox_factory, dataset_dir, tmp_path):
    code = ("import json, os\njson.dump({'metrics': {'x': int.from_bytes(os.urandom(4), 'big')}}, "
            "open('/output/results.json', 'w'))\n")
    sb = docker_sandbox_factory()
    first = prepare_job(code, dataset_dir, tmp_path / "attempt_1")
    assert sb.run(first).succeeded
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "analysis.py").write_text(code)
    (tmp_path / "results.json").write_bytes((first.output_dir / "results.json").read_bytes())
    r = verify_reproducibility(sb, dataset_dir, tmp_path)
    assert not r.identical and "metrics" in r.detail


# ============================================================================= live: standard charts + report
@pytest.mark.llm
@pytest.mark.docker
async def test_live_sales_analysis_outputs(tmp_path, sample_csv_path, docker_sandbox_factory):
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
        run = await _ask(eng, sess.start_run("Why did revenue decline in September compared to August?"),
                         gate, ["approve"])
    finally:
        await eng.close()
    for e in run.events:
        print(f"[{e.agent}] {e.summary}")
    assert run.status == "approved", (run.status, run.stop_reason, run.error)
    names = {Path(c).name for c in run.charts}
    print("charts:", sorted(names))
    standard = {"category_trend.png", "region_breakdown.png", "monthly_trend.png", "product_contribution.png"}
    assert standard <= names, standard - names
    assert run.reproducibility["identical"], run.reproducibility
    text = _pdf_text(Path(run.report_path))
    assert run.final_answer.direct_answer[:40] in text.replace("\n", " ")
    print("report:", run.report_path, f"({len(PdfReader(run.report_path).pages)} pages)")
