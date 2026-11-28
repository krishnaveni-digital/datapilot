"""Reviewer agent: quality gate. Returns APPROVED (+ FINAL ANSWER json) or FEEDBACK.

Besides creating the AutoGen agent this module provides:
* `parse_review()`  - strict verdict parsing: approval only if the FIRST line is
  exactly "APPROVED" (so "NOT APPROVED" or a stray mention never counts).
* `check_grounding()` - every number in the final answer must be traceable to the
  executed output (stdout / results.json). Ungrounded numbers are flagged.
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field

from autogen_agentchat.agents import AssistantAgent
from autogen_core.models import ChatCompletionClient

from agents.coder import fenced_blocks
from agents.prompting import bounded_context, load_prompt
from core.models import FinalAnswer

REVIEWER_NAME = "Reviewer"
_NUM = re.compile(r"(?<![\w.])[-+−]?\$?\s?(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?\s?([kKmMbB](?![a-zA-Z]))?\s?(%)?")
_SCALE = {"k": 1e3, "m": 1e6, "b": 1e9}


def create_reviewer(model_client: ChatCompletionClient) -> AssistantAgent:
    return AssistantAgent(
        name=REVIEWER_NAME,
        description="Checks the executed analysis against the question and data; replies APPROVED or FEEDBACK.",
        model_client=model_client,
        system_message=load_prompt("reviewer_prompt"),
        model_client_stream=False,
        model_context=bounded_context(),
    )


@dataclass
class ReviewVerdict:
    approved: bool
    feedback: str
    final_answer: FinalAnswer | None = None
    answer_error: str | None = None
    raw: str = ""
    bullets: list[str] = field(default_factory=list)


def _first_line(text: str) -> str:
    for line in text.splitlines():
        if line.strip():
            return line.strip().strip("*#` ").rstrip(":").strip().upper()
    return ""


def extract_json(text: str) -> dict | None:
    candidates = [b for lang, b in fenced_blocks(text) if lang in ("json", "")]
    if not candidates:
        start, end = text.find("{"), text.rfind("}")
        if start != -1 and end > start:
            candidates = [text[start:end + 1]]
    for c in reversed(candidates):
        try:
            data = json.loads(c)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict):
            return data
    return None


def _as_str_list(v) -> list[str]:
    return [str(x).strip() for x in v if str(x).strip()] if isinstance(v, list) else []


def parse_final_answer(data: dict) -> FinalAnswer:
    direct = str(data.get("direct_answer", "")).strip()
    if not direct:
        raise ValueError("FINAL ANSWER has no 'direct_answer'.")
    metrics = []
    for m in data.get("metrics", []) if isinstance(data.get("metrics"), list) else []:
        if isinstance(m, dict) and m.get("label") and m.get("value") is not None:
            metric = {"label": str(m["label"]), "value": str(m["value"])}
            if m.get("delta") not in (None, ""):
                metric["delta"] = str(m["delta"])
            metrics.append(metric)
    return FinalAnswer(
        direct_answer=direct,
        key_findings=_as_str_list(data.get("key_findings")),
        metrics=metrics[:6],
        methodology=str(data.get("methodology", "")).strip(),
        suggested_questions=_as_str_list(data.get("suggested_questions"))[:4],
    )


# "VERDICT: APPROVED", "**VERDICT:** APPROVED - all checks pass", "Verdict: FEEDBACK". Text may follow the
# verdict word; "VERDICT: NOT APPROVED" never matches (so it falls through to a rejection).
_VERDICT = re.compile(r"^\W*VERDICT\W*:\W*(APPROVED|FEEDBACK)\b.*$", re.I | re.M)


def parse_review(text: str) -> ReviewVerdict:
    """Strict verdict parsing.

    Preferred format: REVIEW NOTES, then a line 'VERDICT: APPROVED' / 'VERDICT: FEEDBACK'.
    Fallback: the first non-empty line is exactly 'APPROVED' or starts with 'FEEDBACK'.
    Anything else (including 'NOT APPROVED') is a rejection.
    """
    verdicts = _VERDICT.findall(text or "")
    if verdicts:
        # The LAST verdict line counts; content after it is the answer / feedback bullets.
        last = list(_VERDICT.finditer(text))[-1]
        after = text[last.end():]
        if last.group(1).upper() == "APPROVED":
            return _approved(text, after)
        return _feedback(text, after.strip() or _failed_notes(text[:last.start()]))
    if _first_line(text) == "APPROVED":
        return _approved(text, text)
    body = re.sub(r"^\s*\**\s*FEEDBACK\s*\**\s*:?", "", (text or "").strip(), count=1, flags=re.I).strip()
    return _feedback(text, body)


def _failed_notes(notes: str) -> str:
    return "\n".join(f"- {ln.strip().lstrip('0123456789.) ')}" for ln in notes.splitlines() if "FAIL" in ln)


def _feedback(raw: str, body: str) -> ReviewVerdict:
    bullets = [re.sub(r"^\s*(?:[-*•]|\d+[.)])\s+", "", ln).strip()
               for ln in body.splitlines() if re.match(r"^\s*(?:[-*•]|\d+[.)])\s+", ln)]
    return ReviewVerdict(approved=False, feedback=body or (raw or "").strip(), raw=raw or "", bullets=bullets)


def _approved(raw: str, answer_part: str) -> ReviewVerdict:
    verdict = ReviewVerdict(approved=True, feedback="", raw=raw)
    data = extract_json(answer_part)
    if data is None:
        verdict.answer_error = "The Reviewer approved but did not provide a FINAL ANSWER json block."
    else:
        try:
            verdict.final_answer = parse_final_answer(data)
        except ValueError as exc:
            verdict.answer_error = str(exc)
    return verdict


# ----------------------------------------------------------------------------- grounding
def _numbers(text: str) -> list[tuple[float, int, str, bool]]:
    """-> [(value, decimals, original_text, scaled)] with k/M/B scaling applied."""
    out = []
    for m in _NUM.finditer(text):
        whole, frac, scale, _pct = m.groups()
        raw = m.group(0).strip()
        neg = raw.startswith(("-", "−"))
        try:
            v = float(whole.replace(",", "") + (frac or ""))
        except ValueError:
            continue
        if scale:
            v *= _SCALE[scale.lower()]
        out.append((-v if neg else v, len(frac) - 1 if frac else 0, raw, bool(scale)))
    return out


def _is_trivial(v: float, decimals: int, raw: str) -> bool:
    if "%" in raw or "$" in raw or decimals:
        return False
    iv = abs(v)
    return iv <= 31 or 1900 <= iv <= 2100  # counts like "top 5", day/month numbers, years


def check_grounding(answer: FinalAnswer, evidence_text: str) -> list[str]:
    """Return numbers in the answer that cannot be traced to the executed output."""
    source_abs = {abs(v) for v, *_ in _numbers(evidence_text)}
    # Exact differences of two output values (e.g. "fell by $80,935.70" from two reported totals).
    # Matched to the cent on values >= 100, so a coincidental match is practically impossible.
    big = sorted(s for s in source_abs if s >= 100)[:400]
    diffs = {round(abs(a - b), 2) for i, a in enumerate(big) for b in big[i + 1:]}
    texts = [answer.direct_answer, answer.methodology, *answer.key_findings,
             *[f"{m.get('value', '')} {m.get('delta', '')}" for m in answer.metrics]]
    ungrounded: list[str] = []
    for t in texts:
        for v, decimals, raw, scaled in _numbers(t):
            if _is_trivial(v, decimals, raw):
                continue
            a = abs(v)
            if a in source_abs or (decimals == 2 and a >= 100 and round(a, 2) in diffs):
                continue
            ok = False
            for s in source_abs:
                if s == 0:
                    continue
                # Same value at the answer's own precision ("-32.4%" vs -32.42), or - only for scaled
                # forms like "$420.6k"/"0.42M" - within the rounding the scale implies.
                if round(s, decimals) == round(a, decimals) or (scaled and math.isclose(s, a, rel_tol=0.005)):
                    ok = True
                    break
                # A fraction shown as a percentage: output 0.0595 -> answer "5.95%" (same precision).
                if "%" in raw and s < 1 and round(s * 100, decimals) == round(a, decimals):
                    ok = True
                    break
            if not ok:
                ungrounded.append(raw)
    return list(dict.fromkeys(ungrounded))
