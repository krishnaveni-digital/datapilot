"""Reproducible self-correction demonstration (real LLM + real Docker sandbox).

    python -m demo.self_correction_demo ["optional question"]

What happens - all of it real:
1. The real Planner plans the analysis of sample_data/sales_2026.csv.
2. The real Coder writes the script.
3. DEMO FAULT INJECTION: before attempt 1, the Executor deliberately changes one
   column read to the wrong case (e.g. df["discount"] -> df["Discount"]).
4. The script really runs in the Docker sandbox and really fails (KeyError).
5. The real Coder reads the traceback, fixes the root cause, resends the script.
6. The corrected script really runs successfully.

A full transcript (every agent message, every executed script, stdout/stderr)
is written to outputs/demo/self_correction_<timestamp>.json.
Requires OPENAI_API_KEY in .env and the sandbox image (docker build -t datapilot-sandbox:latest sandbox/).
"""
from __future__ import annotations

import asyncio
import json
import sys
from datetime import datetime

from config import PROJECT_ROOT, get_settings
from core.agent_workflow import AnalysisWorkflow
from core.session_manager import get_session
from utils.logging_config import setup_logging

QUESTION = "Why did revenue decline in September compared to August?"


async def main(question: str) -> int:
    settings = get_settings()
    setup_logging("WARNING")
    session = get_session({}, settings)
    csv = PROJECT_ROOT / "sample_data" / "sales_2026.csv"
    session.load_dataset(csv.read_bytes(), csv.name)
    run = session.start_run(question)
    wf = AnalysisWorkflow(session, run, settings=settings, demo_fault_injection=True,
                          on_progress=lambda r: None)
    print(f"Question: {question}\n")
    await wf.execute()

    for e in run.events:
        print(f"  [{e.agent:<9}] {e.summary}")
    print()
    for ex in run.executions:
        status = "OK " if ex.succeeded else "ERR"
        last = ex.stderr.strip().splitlines()[-1] if ex.stderr.strip() else ""
        print(f"  attempt {ex.attempt}: {status} {ex.duration_s:>5.1f}s  {last}")
    if wf.injector and wf.injector.injections:
        inj = wf.injector.injections[0]
        print(f"\n  Injected bug: line {inj['line']}: '{inj['original']}' -> '{inj['injected']}'")
    print(f"\n  Self-corrected: {run.self_corrected} | messages used: {run.messages_used}/"
          f"{settings.max_agent_messages} | tokens: {run.prompt_tokens:,} in / {run.completion_tokens:,} out")
    if run.script_path:
        print(f"  Final working script: {run.script_path}")

    out_dir = settings.output_dir / "demo"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"self_correction_{datetime.now():%Y%m%d_%H%M%S}.json"
    out.write_text(json.dumps({"run": run.to_dict(),
                               "injections": wf.injector.injections if wf.injector else []},
                              indent=2, default=str), encoding="utf-8")
    print(f"  Transcript: {out}")
    return 0 if run.self_corrected else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main(" ".join(sys.argv[1:]) or QUESTION)))
