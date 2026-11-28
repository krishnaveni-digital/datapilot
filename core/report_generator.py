"""PDF report for an approved analysis (reportlab).

Everything in the report comes from the recorded run - the Reviewer-approved
final answer, the charts the sandbox produced, results.json, the execution and
review history and the exact script - nothing is re-generated or summarised by
an LLM here. All dynamic text is XML-escaped before it reaches reportlab's
mini-markup.
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from xml.sax.saxutils import escape

import matplotlib
from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (Image, KeepTogether, PageBreak, Paragraph, Preformatted, SimpleDocTemplate, Spacer,
                                Table, TableStyle)

from core.models import AnalysisRun
from core.output_manager import chart_titles

INK, MUTED, LINE, BRAND = colors.HexColor("#191919"), colors.HexColor("#666666"), colors.HexColor("#e6e6e6"), \
    colors.HexColor("#4338CA")
OK, WARN = colors.HexColor("#15803D"), colors.HexColor("#B45309")
_FONTS_READY = False


def _register_fonts() -> tuple[str, str, str]:
    """DejaVu (shipped with matplotlib) covers ₹ € → – etc.; fall back to Helvetica/Courier."""
    global _FONTS_READY
    ttf = Path(matplotlib.get_data_path()) / "fonts" / "ttf"
    try:
        if not _FONTS_READY:
            pdfmetrics.registerFont(TTFont("DP-Sans", str(ttf / "DejaVuSans.ttf")))
            pdfmetrics.registerFont(TTFont("DP-Sans-Bold", str(ttf / "DejaVuSans-Bold.ttf")))
            pdfmetrics.registerFont(TTFont("DP-Mono", str(ttf / "DejaVuSansMono.ttf")))
            _FONTS_READY = True
        return "DP-Sans", "DP-Sans-Bold", "DP-Mono"
    except Exception:  # font files missing: core fonts still produce a valid (ASCII-safe) report
        return "Helvetica", "Helvetica-Bold", "Courier"


def _styles():
    sans, bold, mono = _register_fonts()

    def mk(name: str, **overrides) -> ParagraphStyle:
        return ParagraphStyle(name, **{"fontName": sans, "textColor": INK, "alignment": TA_LEFT, **overrides})

    return {
        "title": mk("title", fontName=bold, fontSize=20, leading=24, spaceAfter=4),
        "subtitle": mk("subtitle", fontSize=10, leading=14, textColor=MUTED),
        # keepWithNext: a section heading never ends a page on its own (stays with its first chart/table).
        "h2": mk("h2", fontName=bold, fontSize=13, leading=17, spaceBefore=12, spaceAfter=6, textColor=BRAND,
                 keepWithNext=1),
        "answer": mk("answer", fontName=bold, fontSize=12.5, leading=17, spaceAfter=6),
        "body": mk("body", fontSize=10, leading=14, spaceAfter=4),
        "bullet": mk("bullet", fontSize=10, leading=14, leftIndent=12, bulletIndent=2),
        "small": mk("small", fontSize=8.5, leading=11, textColor=MUTED),
        "code": mk("code", fontName=mono, fontSize=7.2, leading=9),
        "cell": mk("cell", fontSize=9, leading=12),
        "cell_bold": mk("cell_bold", fontName=bold, fontSize=9, leading=12),
    }


def _p(text: str, style) -> Paragraph:
    return Paragraph(escape(str(text)), style)


def _table(rows: list[list], widths: list[float], header: bool = True) -> Table:
    t = Table(rows, colWidths=widths, hAlign="LEFT", repeatRows=1 if header else 0)
    cmds = [("VALIGN", (0, 0), (-1, -1), "TOP"), ("LINEBELOW", (0, 0), (-1, -1), 0.5, LINE),
            ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]
    if header:
        cmds.append(("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#EEF2FF")))
    t.setStyle(TableStyle(cmds))
    return t


def _wrap_code(code: str, width: int = 118) -> str:
    out = []
    for line in code.splitlines():
        while len(line) > width:
            out.append(line[:width])
            line = "    " + line[width:]
        out.append(line)
    return "\n".join(out)


def _footer(canvas, doc) -> None:
    canvas.saveState()
    canvas.setFont(_register_fonts()[0], 8)
    canvas.setFillColor(MUTED)
    canvas.drawString(18 * mm, 10 * mm, "DataPilot – Self-Correcting Data Analyst")
    canvas.drawRightString(A4[0] - 18 * mm, 10 * mm, f"Page {doc.page}")
    canvas.restoreState()


def generate_report(run: AnalysisRun, run_dir: Path, *, dataset_name: str, n_rows: int, n_cols: int) -> Path:
    if run.final_answer is None:
        raise ValueError("Cannot build a report without an approved final answer.")
    s = _styles()
    out = run_dir / "reports" / "final_report.pdf"
    out.parent.mkdir(parents=True, exist_ok=True)
    width = A4[0] - 36 * mm
    fa = run.final_answer
    story: list = []

    # ---- header & approval status
    story += [_p("DataPilot – Analysis Report", s["title"]),
              _p(f"Generated {datetime.now():%d %b %Y, %H:%M} · Dataset: {dataset_name} "
                 f"({n_rows:,} rows × {n_cols} columns) · Run {run.run_id}", s["subtitle"]),
              Spacer(1, 8)]
    approved = run.reviewer_approved and run.human_decision == "approved"
    status = ("Approved by the Reviewer agent and by the business user." if approved
              else "NOT APPROVED – these results have not been approved.")
    badge = Table([[_p(status, s["cell_bold"])]], colWidths=[width])
    badge.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#DCFCE7" if approved else "#FEF3C7")),
                               ("TEXTCOLOR", (0, 0), (-1, -1), OK if approved else WARN),
                               ("LEFTPADDING", (0, 0), (-1, -1), 8), ("TOPPADDING", (0, 0), (-1, -1), 6),
                               ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]))
    story += [badge, Spacer(1, 6)]
    if run.ungrounded_numbers:
        story.append(_p("Note: these numbers in the summary could not be traced to the executed output: "
                        + ", ".join(run.ungrounded_numbers), s["small"]))

    # ---- question & answer
    story += [_p("Question", s["h2"]), _p(run.question, s["body"]),
              _p("Answer", s["h2"]), _p(fa.direct_answer, s["answer"])]
    if fa.metrics:
        rows = [[_p("Metric", s["cell_bold"]), _p("Value", s["cell_bold"]), _p("Change", s["cell_bold"])]]
        rows += [[_p(m.get("label", ""), s["cell"]), _p(m.get("value", ""), s["cell_bold"]),
                  _p(m.get("delta", "") or "", s["cell"])] for m in fa.metrics]
        story.append(_table(rows, [width * 0.5, width * 0.28, width * 0.22]))
    if fa.key_findings:
        story.append(_p("Key findings", s["h2"]))
        story += [Paragraph(escape(f), s["bullet"], bulletText="•") for f in fa.key_findings]

    # ---- charts
    titles = chart_titles(run_dir)
    charts = [Path(c) for c in run.charts if Path(c).exists()]
    if charts:
        story.append(_p("Charts", s["h2"]))
        for c in charts:
            iw, ih = ImageReader(str(c)).getSize()
            w = min(width, iw * 0.75)
            h = w * ih / iw
            if h > 120 * mm:
                h, w = 120 * mm, 120 * mm * iw / ih
            caption = titles.get(c.name) or c.stem.replace("_", " ").title()
            story.append(KeepTogether([Image(str(c), width=w, height=h), _p(f"{caption} ({c.name})", s["small"]),
                                       Spacer(1, 8)]))

    # ---- methodology & data quality
    story.append(_p("How the numbers were calculated", s["h2"]))
    if fa.methodology:
        story.append(_p(fa.methodology, s["body"]))
    try:
        dq = json.loads((run_dir / "results.json").read_text(encoding="utf-8")).get("data_quality", {})
    except (OSError, json.JSONDecodeError, AttributeError):
        dq = {}
    if isinstance(dq, dict) and dq:
        rows = [[_p("Data quality", s["cell_bold"]), _p("", s["cell_bold"])]]
        for k, v in dq.items():
            val = "; ".join(map(str, v)) if isinstance(v, list) else str(v)
            rows.append([_p(k.replace("_", " ").capitalize(), s["cell"]), _p(val, s["cell"])])
        story.append(_table(rows, [width * 0.4, width * 0.6]))

    # ---- process / audit trail
    story.append(_p("How DataPilot produced this answer", s["h2"]))
    rows = [[_p("Attempt", s["cell_bold"]), _p("Result", s["cell_bold"]), _p("Time", s["cell_bold"]),
             _p("Details", s["cell_bold"])]]
    for e in run.executions:
        result = "success" if e.succeeded else ("timed out" if e.timed_out else f"failed ({e.kind})")
        last = e.stderr.strip().splitlines()[-1][:110] if (e.stderr.strip() and not e.succeeded) else ""
        rows.append([_p(str(e.attempt), s["cell"]), _p(result, s["cell"]), _p(f"{e.duration_s:.1f}s", s["cell"]),
                     _p(last, s["cell"])])
    story.append(_table(rows, [width * 0.1, width * 0.2, width * 0.1, width * 0.6]))
    fixes = [ev.summary for ev in run.events if ev.agent == "Coder" and ev.summary.startswith("Corrected")]
    reviews = [("APPROVED" if r.approved else "FEEDBACK") for r in run.reviews]
    facts = [f"Self-correction: {len(fixes)} automatic fix(es)" + (f" – {fixes[0]}" if fixes else ""),
             f"Reviewer verdicts: {', '.join(reviews) or 'none'}",
             f"Human decision: {run.human_decision or 'none'}"
             + (f" (requested: \"{run.human_feedback}\")" if run.human_feedback else ""),
             f"Agent messages: {run.messages_used} in the final round · tokens: {run.prompt_tokens:,} in / "
             f"{run.completion_tokens:,} out"]
    if run.demo_fault_injection:
        facts.append("Demo mode: a deliberate bug was injected into the first execution to demonstrate self-correction.")
    if run.reproducibility:
        facts.append(("Reproducibility: PASS – " if run.reproducibility.get("identical") else "Reproducibility: FAIL – ")
                     + run.reproducibility.get("detail", ""))
    story += [Paragraph(escape(f), s["bullet"], bulletText="•") for f in facts]

    # ---- appendix: the exact script
    script = Path(run.script_path) if run.script_path else None
    if script is not None and script.exists():
        story += [PageBreak(), _p("Appendix – analysis.py (the exact script that produced these results)", s["h2"]),
                  _p("Run it again inside the DataPilot sandbox with the same dataset to reproduce every number.",
                     s["small"]), Spacer(1, 4),
                  Preformatted(_wrap_code(script.read_text(encoding="utf-8")), s["code"])]

    doc = SimpleDocTemplate(str(out), pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=16 * mm,
                            bottomMargin=18 * mm, title=f"DataPilot report – {run.question[:80]}",
                            author="DataPilot", subject=run.question)
    doc.build(story, onFirstPage=_footer, onLaterPages=_footer)
    return out
