"""Deterministic fault injection for the self-correction DEMONSTRATION.

The project requires a reproducible demo in which the Coder receives a real
coding error, fixes it, and the corrected script then runs successfully.
LLMs rarely make the *same* mistake twice, so for the demo the Executor
deliberately plants one realistic bug in the FIRST attempt only:

    a dataset column name in a string literal is changed to the wrong case,
    e.g. df["unit_price"]  ->  df["Unit_Price"]   (a classic KeyError)

Everything after that is genuine: the mutated script really runs in the
Docker sandbox, really fails with a real traceback, the real LLM Coder
diagnoses and repairs it, and the repaired script really runs. The injection
is disclosed in the Executor's report ("[DEMO FAULT INJECTION]"), in the
agent log, and in the UI. It is OFF unless explicitly enabled.
"""
from __future__ import annotations

import ast
from collections.abc import Iterable


def _wrong_name(col: str) -> str:
    candidate = col.title() if col.title() != col else col.upper()
    return candidate if candidate != col else col + "_x"


class ColumnTypoInjector:
    """Callable used as SandboxCodeExecutor(fault_injector=...)."""

    def __init__(self, columns: Iterable[str], on_attempts: Iterable[int] = (1,)) -> None:
        self.columns = set(columns)
        self.on_attempts = set(on_attempts)
        self.injections: list[dict] = []

    def __call__(self, attempt: int, code: str) -> tuple[str, str] | None:
        if attempt not in self.on_attempts:
            return None
        try:
            tree = ast.parse(code)
        except SyntaxError:
            return None
        # First string literal (in source order) that is exactly a dataset column, used as a subscript key.
        targets = []
        for node in ast.walk(tree):
            # Only READS (ast.Load): df["Unit_Price"] -> KeyError. Renaming an assignment target would
            # silently create a new column and fail somewhere else - a poor, unpredictable demo.
            if isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load) \
                    and isinstance(node.slice, ast.Constant) \
                    and isinstance(node.slice.value, str) and node.slice.value in self.columns:
                targets.append(node.slice)
        if not targets:
            return None
        target = min(targets, key=lambda n: (n.lineno, n.col_offset))
        lines = code.splitlines(keepends=True)
        line = lines[target.lineno - 1]
        segment = line[target.col_offset:target.end_col_offset]  # includes the quotes
        quote = segment[0]
        bad = _wrong_name(target.value)
        lines[target.lineno - 1] = (line[:target.col_offset] + f"{quote}{bad}{quote}"
                                    + line[target.end_col_offset:])
        new_code = "".join(lines)
        bad_line = lines[target.lineno - 1].strip()
        note = (f"Demo mode: before this attempt the Executor deliberately introduced a bug on line "
                f"{target.lineno}. The line that actually ran was: `{bad_line}`. "
                "Diagnose the error from the traceback and return the full corrected script.")
        self.injections.append({"attempt": attempt, "line": target.lineno, "original": target.value,
                                "injected": bad, "executed_line": bad_line})
        return new_code, note
