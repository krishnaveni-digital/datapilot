"""Static code-validation security tests (Phase 5). Docker sandbox security tests are added in Phase 6."""
from pathlib import Path

import pytest

from core.code_validator import validate_code

REFERENCE = (Path(__file__).parent / "fixtures" / "reference_analysis.py").read_text(encoding="utf-8")
TAIL = '\nimport json\njson.dump({}, open("/output/results.json", "w"))\n'


def test_reference_script_passes():
    r = validate_code(REFERENCE)
    assert r.ok, r.errors
    assert r.warnings == []


@pytest.mark.parametrize("snippet,needle", [
    ("import subprocess\nsubprocess.run(['ls'])", "subprocess"),
    ("import socket", "socket"),
    ("import requests", "requests"),
    ("from urllib import request", "urllib"),
    ("import shutil", "shutil"),
    ("import ctypes", "ctypes"),
    ("import pickle", "pickle"),
    ("import importlib", "importlib"),
    ("import sys", "sys"),
    ("import os\nos.system('id')", "os.system"),
    ("import os as o\no.popen('id')", "os.popen"),
    ("import os\nk = os.environ['OPENAI_API_KEY']", "os.environ"),
    ("import os\nk = os.getenv('OPENAI_API_KEY')", "os.getenv"),
    ("from os import system", "from os import system"),
    ("from os import *", "from os import *"),
    ("eval('1+1')", "eval"),
    ("exec('x=1')", "exec"),
    ("__import__('os')", "__import__"),
    ("compile('1', 'x', 'eval')", "compile"),
    ("x = input()", "input"),
    ("().__class__.__bases__[0].__subclasses__()", "__class__"),
    ("getattr(object, '__subclasses__')", "getattr"),
    ("getattr(object, name)", "getattr"),
    ("print(__builtins__)", "__builtins__"),
    ("import pandas as pd\npd.read_csv('https://evil.example/x.csv')", "URLs"),
    ("import pandas as pd\npd.read_html('page')", "read_html"),
    ("import pandas as pd\npd.read_pickle('/data/x.pkl')", "read_pickle"),
    ("open('/etc/passwd').read()", "outside /data"),
    ("open('/data/../etc/passwd')", "'..'"),
    ("from . import x", "relative"),
])
def test_dangerous_code_rejected(snippet, needle):
    r = validate_code(snippet + TAIL)
    assert not r.ok
    assert any(needle in e for e in r.errors), r.errors


@pytest.mark.parametrize("snippet", [
    "import os\nos.path.join('/output', 'charts')",
    "import os\nos.makedirs('/output/charts', exist_ok=True)",
    "label = 'Revenue / Units'\nratio = '/100'\nfmt = '%Y/%m/%d'",
    "import numpy as np\nimport matplotlib.ticker as mt\nfrom collections import defaultdict",
    "getattr(obj, 'mean')",
    "if __name__ == '__main__':\n    pass",
])
def test_legitimate_code_allowed(snippet):
    r = validate_code(snippet + TAIL)
    assert r.ok, r.errors


def test_syntax_error_reported_with_line():
    r = validate_code("x = (1,\nprint('hi')" + TAIL)
    assert not r.ok and "SyntaxError" in r.errors[0] and "line" in r.errors[0]


def test_results_contract_required():
    r = validate_code("print('hello')")
    assert any("results.json" in e for e in r.errors)


def test_empty_and_oversized_code():
    assert not validate_code("").ok
    assert "larger than" in validate_code("x = 1\n" * 20_000).errors[0]


def test_feedback_is_actionable():
    fb = validate_code("import subprocess" + TAIL).feedback()
    assert fb.startswith("CODE VALIDATION FAILED") and "NOT executed" in fb and "subprocess" in fb


def test_validator_never_executes_code(tmp_path):
    marker = tmp_path / "pwned"
    validate_code(f"open(r'{marker}', 'w').write('x')" + TAIL)
    assert not marker.exists()


# ============================================================================= Docker sandbox security (Phase 6)
# These run raw code straight in the container (bypassing the static validator) to prove
# the CONTAINER itself contains malicious code, independently of the validator.
import json  # noqa: E402

from core.sandbox import collect_artifacts, prepare_job  # noqa: E402

PROBE = r'''
import json, os, socket, threading
r = {}
def attempt(name, fn):
    try:
        fn(); r[name] = "ALLOWED"
    except Exception as e:
        r[name] = f"blocked: {type(e).__name__}"
attempt("network_tcp", lambda: socket.create_connection(("1.1.1.1", 53), timeout=3))
attempt("dns", lambda: socket.getaddrinfo("example.com", 80))
attempt("write_rootfs", lambda: open("/etc/pwned", "w").write("x"))
attempt("write_data", lambda: open("/data/pwned", "w").write("x"))
attempt("write_workspace", lambda: open("/workspace/pwned", "w").write("x"))
attempt("write_tmp", lambda: open("/tmp/ok", "w").write("x"))
attempt("write_output", lambda: open("/output/ok", "w").write("x"))
attempt("read_data", lambda: open("/data/sales_2026.csv").read(10))
r["uid"] = os.getuid(); r["gid"] = os.getgid()
r["cap_eff"] = [l.split()[1] for l in open("/proc/self/status") if l.startswith("CapEff")][0]
r["no_new_privs"] = [l.split()[1] for l in open("/proc/self/status") if l.startswith("NoNewPrivs")][0]
r["env_keys"] = sorted(os.environ)
r["docker_sock"] = os.path.exists("/var/run/docker.sock")
threads = []
def spawn():
    for _ in range(400):
        t = threading.Thread(target=lambda: __import__("time").sleep(5)); t.start(); threads.append(t)
attempt("400_threads", spawn)
r["threads_started"] = len(threads)
print(json.dumps(r))
'''


@pytest.fixture(scope="module")
def probe_result(docker_sandbox_factory, tmp_path_factory, monkeypatch_module=None):
    import os as _os
    import shutil as _sh
    from tests.conftest import SAMPLE_CSV
    tmp = tmp_path_factory.mktemp("probe")
    (tmp / "input").mkdir()
    _sh.copy(SAMPLE_CSV, tmp / "input" / SAMPLE_CSV.name)
    # A secret in the HOST environment must never reach the container.
    _os.environ["DATAPILOT_TEST_SECRET"] = "sk-should-never-leak"
    try:
        job = prepare_job(PROBE, tmp / "input", tmp / "job")
        res = docker_sandbox_factory(timeout_s=30).run(job)
    finally:
        _os.environ.pop("DATAPILOT_TEST_SECRET", None)
    assert res.exit_code == 0, res.stderr
    return json.loads(res.stdout.strip().splitlines()[-1]), tmp


@pytest.mark.docker
def test_sandbox_has_no_network(probe_result):
    r, _ = probe_result
    assert r["network_tcp"].startswith("blocked") and r["dns"].startswith("blocked")


@pytest.mark.docker
def test_sandbox_filesystem_is_restricted(probe_result):
    r, tmp = probe_result
    for k in ("write_rootfs", "write_data", "write_workspace"):
        assert r[k].startswith("blocked"), (k, r[k])
    assert r["write_tmp"] == "ALLOWED" and r["write_output"] == "ALLOWED" and r["read_data"] == "ALLOWED"
    assert not (tmp / "input" / "pwned").exists()


@pytest.mark.docker
def test_sandbox_runs_unprivileged(probe_result):
    r, _ = probe_result
    assert r["uid"] == 10001 and r["gid"] == 10001
    assert int(r["cap_eff"], 16) == 0          # no Linux capabilities at all
    assert r["no_new_privs"] == "1"
    assert r["docker_sock"] is False


@pytest.mark.docker
def test_sandbox_receives_no_secrets(probe_result):
    r, _ = probe_result
    # Exact allowlist: only variables baked into the sandbox image itself.
    # (GPG_KEY / PYTHON_SHA256 are PUBLIC metadata set by the official python base image.)
    allowed = {"GPG_KEY", "HOME", "HOSTNAME", "LANG", "MPLBACKEND", "MPLCONFIGDIR", "PATH",
               "PIP_DISABLE_PIP_VERSION_CHECK", "PIP_NO_CACHE_DIR", "PYTHONDONTWRITEBYTECODE",
               "PYTHONHASHSEED", "PYTHONUNBUFFERED", "PYTHON_SHA256", "PYTHON_VERSION"}
    assert set(r["env_keys"]) <= allowed, set(r["env_keys"]) - allowed
    assert "DATAPILOT_TEST_SECRET" not in r["env_keys"] and "OPENAI_API_KEY" not in r["env_keys"]


@pytest.mark.docker
def test_sandbox_process_limit(probe_result):
    r, _ = probe_result
    assert r["400_threads"].startswith("blocked") and r["threads_started"] < 128


@pytest.mark.docker
def test_sandbox_symlink_escape_not_followed(docker_sandbox_factory, dataset_dir, tmp_path):
    code = ("import os\nos.symlink('/data/sales_2026.csv', '/output/results.json')\n"
            "os.makedirs('/output/charts')\nos.symlink('/etc/passwd', '/output/charts/x.png')\n")
    job = prepare_job(code, dataset_dir, tmp_path / "job")
    assert docker_sandbox_factory().run(job).exit_code == 0
    art = collect_artifacts(job.output_dir)
    assert art.results is None and art.charts == []
    assert sum("symlink" in x for x in art.rejected) == 2
