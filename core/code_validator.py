"""Static validation of AI-generated code BEFORE it reaches the sandbox.

This is defence in depth and fast feedback for the Coder - NOT the security
boundary. The Docker sandbox (no network, read-only rootfs, non-root, resource
limits) is what actually contains the code. The validator rejects obvious
escape attempts and contract violations so they never cost a sandbox run, and
its messages are written so the Coder can fix them on the next turn.

Never executes or imports the code - it only parses it with `ast`.
"""
from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field

MAX_CODE_BYTES = 60_000

ALLOWED_MODULES = {
    "pandas", "numpy", "matplotlib",
    "json", "math", "statistics", "datetime", "calendar", "pathlib", "os", "re",
    "collections", "itertools", "functools", "warnings", "textwrap", "decimal",
    "typing", "dataclasses", "__future__", "string", "operator", "numbers",
}
# Anything under these (pandas.io.*, matplotlib.*) is fine; explicit denials below win.
DENIED_SUBMODULES = {"pandas.io.clipboard", "numpy.ctypeslib", "numpy.distutils"}

DENIED_CALLS = {"eval", "exec", "compile", "__import__", "input", "breakpoint", "globals", "locals",
                "vars", "memoryview", "help", "exit", "quit"}
DENIED_OS_ATTRS = {"system", "popen", "spawnl", "spawnle", "spawnlp", "spawnv", "spawnve", "spawnvp",
                   "execl", "execle", "execlp", "execv", "execve", "execvp", "fork", "forkpty", "kill",
                   "killpg", "environ", "getenv", "putenv", "unsetenv", "chmod", "chown", "setuid",
                   "symlink", "link", "rmdir", "removedirs", "remove", "unlink", "chdir", "chroot"}
ALLOWED_DUNDERS = {"__name__", "__main__", "__file__", "__future__", "__init__"}
# pandas readers/writers that touch the network or the clipboard.
DENIED_PANDAS_FUNCS = {"read_clipboard", "to_clipboard", "read_html", "read_sql", "read_sql_query",
                       "read_sql_table", "read_gbq", "to_gbq", "read_pickle", "to_pickle"}
_URL = re.compile(r"^\s*(https?|ftp|s3|gs|file)://", re.I)
_ALLOWED_PATH_PREFIXES = ("/data", "/output")
# Looks like an absolute POSIX path ("/etc/passwd", "/tmp/x"), not a label like "/100" or " / ".
_ABS_PATH = re.compile(r"^/[A-Za-z_.][\w.\-]*(/[\w.\-]*)*$")


@dataclass
class ValidationResult:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors

    def feedback(self) -> str:
        """Message returned to the Coder (formatted like an execution failure)."""
        lines = ["CODE VALIDATION FAILED - the script was NOT executed. Fix these problems and resend the full script:"]
        lines += [f"- {e}" for e in self.errors]
        if self.warnings:
            lines += ["Warnings:"] + [f"- {w}" for w in self.warnings]
        return "\n".join(lines)


class _Visitor(ast.NodeVisitor):
    def __init__(self, result: ValidationResult) -> None:
        self.r = result
        self.os_aliases: set[str] = set()
        self.pd_aliases: set[str] = {"pd", "pandas"}
        self.saw_results_json = False
        self.saw_agg = False

    # imports -------------------------------------------------------------
    def _check_module(self, name: str, lineno: int) -> None:
        root = name.split(".")[0]
        if root not in ALLOWED_MODULES:
            self.r.errors.append(f"line {lineno}: import of '{name}' is not allowed "
                                 f"(allowed: pandas, numpy, matplotlib and basic standard library).")
        elif any(name == d or name.startswith(d + ".") for d in DENIED_SUBMODULES):
            self.r.errors.append(f"line {lineno}: import of '{name}' is not allowed.")

    def visit_Import(self, node: ast.Import) -> None:
        for a in node.names:
            self._check_module(a.name, node.lineno)
            if a.name == "os":
                self.os_aliases.add(a.asname or "os")
            if a.name == "pandas":
                self.pd_aliases.add(a.asname or "pandas")
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.level:
            self.r.errors.append(f"line {node.lineno}: relative imports are not allowed.")
        mod = node.module or ""
        self._check_module(mod, node.lineno)
        if mod == "os":
            for a in node.names:
                if a.name in DENIED_OS_ATTRS or a.name == "*":
                    self.r.errors.append(f"line {node.lineno}: 'from os import {a.name}' is not allowed.")
        for a in node.names:
            if a.name.startswith("__") and a.name not in ALLOWED_DUNDERS:
                self.r.errors.append(f"line {node.lineno}: importing '{a.name}' is not allowed.")
        self.generic_visit(node)

    # calls / attributes -------------------------------------------------
    def visit_Call(self, node: ast.Call) -> None:
        f = node.func
        if isinstance(f, ast.Name) and f.id in DENIED_CALLS:
            self.r.errors.append(f"line {node.lineno}: calling '{f.id}()' is not allowed.")
        if isinstance(f, ast.Name) and f.id in {"getattr", "setattr", "delattr"} and len(node.args) >= 2:
            arg = node.args[1]
            if not (isinstance(arg, ast.Constant) and isinstance(arg.value, str)
                    and not arg.value.startswith("__")):
                self.r.errors.append(f"line {node.lineno}: dynamic '{f.id}' with a non-literal or dunder "
                                     "attribute name is not allowed.")
        if isinstance(f, ast.Attribute):
            if f.attr in DENIED_PANDAS_FUNCS:
                self.r.errors.append(f"line {node.lineno}: '{f.attr}()' is not allowed in the sandbox.")
            if f.attr == "show" and isinstance(f.value, ast.Name) and f.value.id == "plt":
                self.r.warnings.append(f"line {node.lineno}: plt.show() has no effect; save charts with savefig.")
            if f.attr == "use" and isinstance(f.value, ast.Name) and f.value.id == "matplotlib":
                self.saw_agg = True
        self.generic_visit(node)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if node.attr.startswith("__") and node.attr not in ALLOWED_DUNDERS:
            self.r.errors.append(f"line {node.lineno}: access to '{node.attr}' is not allowed.")
        if isinstance(node.value, ast.Name) and node.value.id in self.os_aliases and node.attr in DENIED_OS_ATTRS:
            self.r.errors.append(f"line {node.lineno}: 'os.{node.attr}' is not allowed.")
        self.generic_visit(node)

    def visit_Name(self, node: ast.Name) -> None:
        if node.id in {"__builtins__", "__loader__", "__spec__"}:
            self.r.errors.append(f"line {node.lineno}: access to '{node.id}' is not allowed.")
        self.generic_visit(node)

    # string constants: URLs and paths ----------------------------------------
    def visit_Constant(self, node: ast.Constant) -> None:
        if isinstance(node.value, str):
            v = node.value
            if _URL.match(v):
                self.r.errors.append(f"line {node.lineno}: network/file URLs are not allowed ({v[:40]!r}).")
            if "results.json" in v:
                self.saw_results_json = True
            if _ABS_PATH.match(v) and not v.startswith(_ALLOWED_PATH_PREFIXES):
                self.r.errors.append(f"line {node.lineno}: path {v!r} is outside /data and /output.")
            if ".." in v.split("/"):
                self.r.errors.append(f"line {node.lineno}: parent-directory path segments ('..') are not allowed.")


def validate_code(code: str) -> ValidationResult:
    r = ValidationResult()
    if not code or not code.strip():
        r.errors.append("No Python code was provided. Reply with one ```python code block.")
        return r
    if len(code.encode("utf-8")) > MAX_CODE_BYTES:
        r.errors.append(f"The script is larger than {MAX_CODE_BYTES // 1000} KB; simplify it.")
        return r
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        r.errors.append(f"SyntaxError on line {exc.lineno}: {exc.msg}"
                        + (f" -> {exc.text.strip()}" if exc.text else ""))
        return r
    v = _Visitor(r)
    v.visit(tree)
    if not v.saw_results_json:
        r.errors.append("The script must write its results to /output/results.json (see RESULTS CONTRACT).")
    if not v.saw_agg and "pyplot" in code:
        r.warnings.append("Call matplotlib.use('Agg') before importing pyplot.")
    # de-duplicate while preserving order
    r.errors = list(dict.fromkeys(r.errors))
    r.warnings = list(dict.fromkeys(r.warnings))
    return r
