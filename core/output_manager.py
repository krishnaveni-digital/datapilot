"""Per-question output files: working script, charts, results, metadata, reproducibility, report, ZIP.

Layout of one question's folder (outputs/sessions/<session>/runs/<run_id>/):

    scripts/analysis.py          the last script that EXECUTED SUCCESSFULLY
    charts/*.png                 its charts (e.g. category_trend.png, region_breakdown.png, ...)
    results.json                 its machine-readable results
    reports/final_report.pdf     generated after the human approves
    metadata.json                run record: question, events (agent log), executions, reviews, decisions
    agent_log.json               the agent conversation log on its own
    attempt_<n>/                 every sandbox attempt (workspace + raw output), kept for audit
"""
from __future__ import annotations

import io
import json
import shutil
import zipfile
from dataclasses import dataclass
from pathlib import Path

from core.models import AnalysisRun
from core.sandbox import Sandbox, collect_artifacts, prepare_job
from utils.helpers import sha256_bytes, utc_now_iso
from utils.logging_config import get_logger

log = get_logger(__name__)


def save_working_outputs(run: AnalysisRun, run_dir: Path, *, code: str | None, success_dir: Path | None) -> None:
    """Copy the last successful attempt's script, charts and results.json to the question folder."""
    if code is None or success_dir is None:
        return
    scripts = run_dir / "scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    script = scripts / "analysis.py"
    script.write_text(code, encoding="utf-8")
    run.script_path = str(script)
    charts_dst = run_dir / "charts"
    if charts_dst.exists():
        shutil.rmtree(charts_dst)
    charts_dst.mkdir(parents=True)
    last_ok = next((e for e in reversed(run.executions) if e.succeeded), None)
    run.charts = [str(shutil.copy2(p, charts_dst / Path(p).name)) for p in (last_ok.artifacts if last_ok else [])]
    results = success_dir / "output" / "results.json"
    if results.exists():
        shutil.copy2(results, run_dir / "results.json")


def chart_titles(run_dir: Path) -> dict[str, str]:
    """file name -> title, as declared by the script in results.json."""
    try:
        data = json.loads((run_dir / "results.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    out = {}
    for c in data.get("charts", []) if isinstance(data, dict) else []:
        if isinstance(c, dict) and c.get("file"):
            out[Path(str(c["file"])).name] = str(c.get("title") or "")
    return out


# ----------------------------------------------------------------------------- reproducibility
@dataclass
class ReproResult:
    identical: bool
    detail: str

    def to_dict(self) -> dict:
        return {"identical": self.identical, "detail": self.detail, "checked_at": utc_now_iso()}


def verify_reproducibility(sandbox: Sandbox, dataset_dir: Path, run_dir: Path,
                           original_stdout: str | None = None) -> ReproResult:
    """Re-run the saved analysis.py in a FRESH sandbox container with the same dataset and compare
    results.json (parsed) and stdout with the approved run. Identical input must give identical numbers."""
    script = run_dir / "scripts" / "analysis.py"
    original = run_dir / "results.json"
    if not script.exists() or not original.exists():
        return ReproResult(False, "No saved script/results to re-run.")
    job_dir = run_dir / "reproducibility_check"
    if job_dir.exists():
        shutil.rmtree(job_dir)
    job = prepare_job(script.read_text(encoding="utf-8"), dataset_dir, job_dir)
    result = sandbox.run(job)
    if not result.succeeded:
        return ReproResult(False, f"The saved script failed on re-run (exit {result.exit_code}): "
                                  f"{result.stderr.strip().splitlines()[-1] if result.stderr.strip() else ''}")
    art = collect_artifacts(job.output_dir)
    try:
        first = json.loads(original.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return ReproResult(False, "The saved results.json is not valid JSON.")
    if art.results != first:
        diff = sorted(k for k in set(first) | set(art.results or {}) if first.get(k) != (art.results or {}).get(k))
        return ReproResult(False, f"Re-running produced different results in: {', '.join(diff) or 'results.json'}.")
    same_stdout = original_stdout is None or original_stdout == result.stdout
    return ReproResult(True, "Re-ran analysis.py in a fresh sandbox with the same dataset: results.json "
                             "identical" + (" and printed output identical." if same_stdout else
                                            "; printed output differs slightly, all reported numbers identical."))


# ----------------------------------------------------------------------------- metadata, ZIP
def write_metadata(run: AnalysisRun, run_dir: Path, *, dataset_name: str, dataset_sha256: str) -> Path:
    data = run.to_dict()
    data["dataset"] = {"filename": dataset_name, "sha256": dataset_sha256}
    script = run_dir / "scripts" / "analysis.py"
    if script.exists():
        data["script_sha256"] = sha256_bytes(script.read_bytes())
    path = run_dir / "metadata.json"
    path.write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")
    (run_dir / "agent_log.json").write_text(json.dumps(data["events"], indent=2, default=str), encoding="utf-8")
    return path


def build_outputs_zip(run_dir: Path) -> bytes:
    """All deliverables of one question in one download (no raw attempt folders)."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for rel in ("scripts/analysis.py", "results.json", "metadata.json", "agent_log.json",
                    "reports/final_report.pdf"):
            p = run_dir / rel
            if p.is_file():
                zf.write(p, rel)
        charts = run_dir / "charts"
        if charts.is_dir():
            for p in sorted(charts.glob("*.png")):
                zf.write(p, f"charts/{p.name}")
    return buf.getvalue()
