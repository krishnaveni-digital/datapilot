"""Deterministic (non-LLM) checks on a successful execution's output.

The results are given to the Reviewer as evidence ("AUTOMATED CHECKS") so its
verdict rests on facts, e.g. a chart without a y-axis label is detected from the
real matplotlib figure, not guessed. FAIL = must be fixed before approval;
WARN = the Reviewer should judge.
"""
from __future__ import annotations

import ast
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

_UNIT_HINT = re.compile(r"(\(.+\)|%|\bUSD\b|\$|€|£|₹|\bunits?\b|\bcount\b|\bnumber of\b|\bshare\b|\bqty\b"
                        r"|\bquantity\b|\brate\b|\bratio\b|\bdays?\b|\bmonths?\b|\byears?\b)", re.I)


# A label that is a format specification rather than a value: "%,.0f", "%.1f%%", "{:,.0f}", "{x:,.2f}".
_FORMAT_LEAK = re.compile(r"%[-+ #0,]*\d*(\.\d+)?[dfegs%]|\{[a-z_]*:[^}]*\}", re.I)


@dataclass
class Check:
    status: Literal["PASS", "WARN", "FAIL"]
    message: str


def _walk_values(obj, path="results"):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from _walk_values(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj[:200]):
            yield from _walk_values(v, f"{path}[{i}]")
    else:
        yield path, obj


def _bad_number(v) -> bool:
    if isinstance(v, float):
        return math.isnan(v) or math.isinf(v)
    if isinstance(v, str):
        return v.strip().lower() in {"nan", "inf", "-inf", "infinity", "none", "null", "n/a"}
    return False


def referenced_names(code: str) -> set[str]:
    """String literals and attribute names in the code (df["discount"], df.discount, usecols=[...])."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return set()
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            names.add(node.value)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
    return names


def check_revenue_rule(code: str, revenue_columns: list[str]) -> Check | None:
    """If the script computes revenue, it must read every column the REVENUE RULE requires."""
    if not revenue_columns or not re.search(r"revenue", code, re.I):
        return None
    missing = [c for c in revenue_columns if c not in referenced_names(code)]
    if missing:
        return Check("FAIL", "Revenue is computed without the column(s) "
                             + ", ".join(f"`{c}`" for c in missing)
                             + " required by the REVENUE RULE (" + " × ".join(f"`{c}`" for c in revenue_columns)
                             + " with the discount applied).")
    return Check("PASS", "Revenue calculation reads all REVENUE RULE columns: "
                         + ", ".join(f"`{c}`" for c in revenue_columns) + ".")


def run_checks(results: dict, charts: list[Path], chart_meta: list[dict], *,
               code: str | None = None, revenue_columns: list[str] | None = None) -> list[Check]:
    checks: list[Check] = []
    if code is not None and revenue_columns:
        rule = check_revenue_rule(code, revenue_columns)
        if rule is not None:
            checks.append(rule)
    if code is not None and {"twinx", "twiny"} & referenced_names(code):
        checks.append(Check("FAIL", "A chart uses a second value axis (twinx/twiny). Dual-axis charts mislead; "
                                    "show measures with different units in separate charts."))

    metrics = results.get("metrics")
    if not isinstance(metrics, dict) or not metrics:
        checks.append(Check("FAIL", "results.json has no 'metrics' with headline numbers."))
    else:
        non_numeric = [k for k, v in metrics.items() if not isinstance(v, (int, float)) or isinstance(v, bool)]
        if non_numeric:
            checks.append(Check("WARN", f"Non-numeric metric values: {', '.join(non_numeric[:8])}."))
        else:
            checks.append(Check("PASS", f"{len(metrics)} numeric headline metrics reported."))

    bad = [p for p, v in _walk_values({k: results.get(k) for k in ("metrics", "tables")}) if _bad_number(v)]
    nulls = [p for p, v in _walk_values({k: results.get(k) for k in ("metrics", "tables")}) if v is None]
    if bad:
        checks.append(Check("FAIL", f"Invalid numbers (NaN/inf) in results: {', '.join(bad[:6])}."))
    if nulls:
        checks.append(Check("WARN", f"{len(nulls)} missing (null) values in results, e.g. {', '.join(nulls[:4])}."))
    if not bad and not nulls:
        checks.append(Check("PASS", "No NaN, infinite or missing values in metrics/tables."))

    if "data_quality" not in results:
        checks.append(Check("WARN", "results.json does not report data-quality handling ('data_quality')."))

    produced = {p.name for p in charts}
    listed = {Path(str(c.get("file", ""))).name for c in results.get("charts", []) if isinstance(c, dict)}
    missing = sorted(listed - produced)
    if missing:
        checks.append(Check("FAIL", f"Charts listed in results.json were not produced: {', '.join(missing)}."))
    if not charts:
        checks.append(Check("WARN", "No charts were produced."))

    meta_by_file = {m.get("file"): m for m in chart_meta}
    for name in sorted(produced):
        meta = meta_by_file.get(name)
        if meta is None:
            checks.append(Check("WARN", f"{name}: no chart metadata captured (saved without matplotlib?)."))
            continue
        data_axes = [a for a in meta.get("axes", []) if a.get("has_data")]
        title = meta.get("suptitle") or next((a["title"] for a in data_axes if a.get("title")), "")
        problems = []
        if not title.strip():
            problems.append("no title")
        for a in data_axes:
            if not a.get("xlabel", "").strip():
                problems.append("missing x-axis label")
            if not a.get("ylabel", "").strip():
                problems.append("missing y-axis label")
        leaked = sorted({t for a in data_axes for t in a.get("texts", []) if _FORMAT_LEAK.search(t)})
        if leaked:
            problems.append(f"value labels show an unformatted pattern ({', '.join(repr(t) for t in leaked[:3])}) "
                            "instead of numbers - use ax.bar_label(..., fmt='{:,.0f}')")
        if problems:
            checks.append(Check("FAIL", f"{name}: {', '.join(dict.fromkeys(problems))}."))
            continue
        labels = " ".join(f"{a.get('xlabel', '')} {a.get('ylabel', '')}" for a in data_axes)
        if not _UNIT_HINT.search(labels):
            checks.append(Check("WARN", f"{name}: axis labels show no measurement unit "
                                        f"(x='{data_axes[0].get('xlabel')}', y='{data_axes[0].get('ylabel')}')."))
        else:
            checks.append(Check("PASS", f"{name}: title '{title}', x='{data_axes[0].get('xlabel')}', "
                                        f"y='{data_axes[0].get('ylabel')}'."))
    return checks


def format_checks(checks: list[Check]) -> str:
    return "\n".join(f"- [{c.status}] {c.message}" for c in checks) or "- (no checks)"


def has_failures(checks: list[Check]) -> bool:
    return any(c.status == "FAIL" for c in checks)
