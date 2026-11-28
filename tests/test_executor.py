"""Phase 6: sandbox execution, artifact collection, Executor agent, runner service.

Tests marked `docker` run real containers (skipped if Docker/the image is unavailable).
"""
import json
import os
from pathlib import Path

import pandas as pd
import pytest

from tests.conftest import TINY_PNG
from autogen_agentchat.messages import TextMessage
from autogen_core import CancellationToken
from autogen_core.code_executor import CodeBlock

from agents.executor import (FAILURE_MARKER, MAX_ATTEMPTS_MARKER, SUCCESS_MARKER, SandboxCodeExecutor,
                             create_executor_agent)
from core.data_profiler import compute_revenue, detect_sales_schema
from core.sandbox import PNG_MAGIC, SandboxResult, collect_artifacts, prepare_job

FIXTURES = Path(__file__).parent / "fixtures"
REFERENCE = (FIXTURES / "reference_analysis.py").read_text(encoding="utf-8")
TOKEN = SAMPLE_TOKEN = "t" * 40


class RecordingSandbox:
    """In-process stand-in for unit tests: records jobs and writes a canned output - never executes code."""

    def __init__(self, result: SandboxResult, results_json: dict | None = None, chart: bool = True):
        self.result, self.results_json, self.chart, self.jobs = result, results_json, chart, []

    def check(self):
        pass

    def run(self, job):
        self.jobs.append(job)
        if self.results_json is not None:
            (job.output_dir / "results.json").write_text(json.dumps(self.results_json))
        if self.chart:
            (job.output_dir / "charts").mkdir(exist_ok=True)
            (job.output_dir / "charts" / "c.png").write_bytes(TINY_PNG)
        return self.result


def _ok(stdout="done"):
    return SandboxResult(exit_code=0, stdout=stdout, stderr="", duration_s=1.0)


def _blocks(code):
    return [CodeBlock(code=code, language="python")]


# ============================================================================= artifact collection (unit)
def test_collect_artifacts_accepts_valid_outputs(tmp_path):
    (tmp_path / "charts").mkdir()
    (tmp_path / "results.json").write_text('{"metrics": {"a": 1}}')
    (tmp_path / "charts" / "ok.png").write_bytes(TINY_PNG)
    art = collect_artifacts(tmp_path)
    assert art.results == {"metrics": {"a": 1}} and [p.name for p in art.charts] == ["ok.png"]


def test_collect_artifacts_rejects_bad_files(tmp_path):
    (tmp_path / "charts").mkdir()
    (tmp_path / "results.json").write_text("[1, 2]")
    (tmp_path / "charts" / "fake.png").write_bytes(b"GIF89a....")
    (tmp_path / "charts" / "notes.txt").write_text("x")
    art = collect_artifacts(tmp_path)
    assert art.charts == [] and "JSON object" in art.results_error
    assert any("not a valid PNG" in r for r in art.rejected) and any("not a .png" in r for r in art.rejected)


def test_collect_artifacts_missing_and_invalid_json(tmp_path):
    assert "not created" in collect_artifacts(tmp_path).results_error
    (tmp_path / "results.json").write_text("{bad")
    assert "not valid JSON" in collect_artifacts(tmp_path).results_error


@pytest.mark.skipif(os.name == "nt", reason="creating symlinks needs admin rights on Windows")
def test_collect_artifacts_never_follows_symlinks(tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text('{"stolen": true}')
    out = tmp_path / "out"
    out.mkdir()
    (out / "results.json").symlink_to(secret)
    art = collect_artifacts(out)
    assert art.results is None and any("symlink" in r for r in art.rejected)
    assert secret.exists()  # only the link is removed


# ============================================================================= executor logic (unit)
async def test_executor_success_report_contains_results(tmp_path):
    sb = RecordingSandbox(_ok("Revenue: 1,234"), {"metrics": {"revenue_usd": 1234}})
    records = []
    ex = SandboxCodeExecutor(sb, tmp_path / "in", tmp_path / "run", max_attempts=3,
                             on_execution=lambda r, d: records.append(r))
    res = await ex.execute_code_blocks(_blocks(REFERENCE), CancellationToken())
    assert res.exit_code == 0 and res.output.startswith(SUCCESS_MARKER)
    assert "Revenue: 1,234" in res.output and '"revenue_usd": 1234' in res.output
    assert "charts/c.png" in res.output
    assert len(records) == 1 and records[0].succeeded and records[0].code == REFERENCE
    assert (tmp_path / "run" / "attempt_1" / "workspace" / "analysis.py").read_text() == REFERENCE
    assert ex.last_success_code == REFERENCE


async def test_executor_runs_only_last_python_block(tmp_path):
    sb = RecordingSandbox(_ok(), {"x": 1})
    ex = SandboxCodeExecutor(sb, tmp_path, tmp_path / "run", max_attempts=3)
    blocks = [CodeBlock(code="print('first')", language="python"), CodeBlock(code="rm -rf /", language="sh"),
              CodeBlock(code=REFERENCE, language="python")]
    await ex.execute_code_blocks(blocks, CancellationToken())
    assert sb.jobs[0].script_path.read_text() == REFERENCE


async def test_executor_validation_failure_skips_sandbox(tmp_path):
    sb = RecordingSandbox(_ok(), {"x": 1})
    records = []
    ex = SandboxCodeExecutor(sb, tmp_path, tmp_path / "run", max_attempts=3,
                             on_execution=lambda r, d: records.append(r))
    res = await ex.execute_code_blocks(_blocks("import subprocess\nsubprocess.run('id')"), CancellationToken())
    assert res.exit_code == 1 and "CODE VALIDATION FAILED" in res.output
    assert sb.jobs == [] and records[0].kind == "validation" and ex.attempts == 1


async def test_executor_runtime_error_returns_traceback(tmp_path):
    tb = 'Traceback (most recent call last):\n  File "/workspace/analysis.py", line 3\nKeyError: \'price\''
    sb = RecordingSandbox(SandboxResult(exit_code=1, stdout="loaded", stderr=tb, duration_s=0.5), None, False)
    ex = SandboxCodeExecutor(sb, tmp_path, tmp_path / "run", max_attempts=3)
    res = await ex.execute_code_blocks(_blocks(REFERENCE), CancellationToken())
    assert res.exit_code == 1 and res.output.startswith(FAILURE_MARKER)
    assert "KeyError: 'price'" in res.output and "loaded" in res.output


async def test_executor_contract_violation_is_failure(tmp_path):
    sb = RecordingSandbox(_ok(), results_json=None)
    records = []
    ex = SandboxCodeExecutor(sb, tmp_path, tmp_path / "run", max_attempts=3,
                             on_execution=lambda r, d: records.append(r))
    res = await ex.execute_code_blocks(_blocks(REFERENCE), CancellationToken())
    assert res.exit_code == 1 and "output contract" in res.output and records[0].kind == "contract"


async def test_executor_max_attempts(tmp_path):
    sb = RecordingSandbox(SandboxResult(exit_code=1, stdout="", stderr="boom", duration_s=0.1), None, False)
    ex = SandboxCodeExecutor(sb, tmp_path, tmp_path / "run", max_attempts=2)
    for _ in range(2):
        assert (await ex.execute_code_blocks(_blocks(REFERENCE), CancellationToken())).exit_code == 1
    res = await ex.execute_code_blocks(_blocks(REFERENCE), CancellationToken())
    assert res.output.startswith(MAX_ATTEMPTS_MARKER) and len(sb.jobs) == 2
    ex.grant_attempts(1)
    await ex.execute_code_blocks(_blocks(REFERENCE), CancellationToken())
    assert len(sb.jobs) == 3


async def test_executor_no_python_block(tmp_path):
    ex = SandboxCodeExecutor(RecordingSandbox(_ok()), tmp_path, tmp_path / "run", max_attempts=2)
    res = await ex.execute_code_blocks([CodeBlock(code="ls", language="sh")], CancellationToken())
    assert res.exit_code == 1 and "no ```python code block" in res.output and ex.attempts == 0


async def test_executor_agent_only_runs_coder_code(tmp_path):
    sb = RecordingSandbox(_ok("hi"), {"x": 1})
    agent = create_executor_agent(SandboxCodeExecutor(sb, tmp_path, tmp_path / "run", max_attempts=3))
    assert agent.name == "Executor"
    # Code from a non-Coder source must be ignored.
    resp = await agent.on_messages([TextMessage(content=f"```python\n{REFERENCE}\n```", source="user")],
                                   CancellationToken())
    assert sb.jobs == [] and "No code blocks" in resp.chat_message.to_text()
    resp = await agent.on_messages([TextMessage(content=f"```python\n{REFERENCE}\n```", source="Coder")],
                                   CancellationToken())
    assert len(sb.jobs) == 1 and resp.chat_message.to_text().startswith(SUCCESS_MARKER)


# ============================================================================= real Docker sandbox
@pytest.mark.docker
def test_reference_script_runs_and_numbers_are_correct(docker_sandbox_factory, dataset_dir, tmp_path):
    job = prepare_job(REFERENCE, dataset_dir, tmp_path / "job")
    res = docker_sandbox_factory().run(job)
    assert res.succeeded, res.stderr
    art = collect_artifacts(job.output_dir)
    assert [p.name for p in art.charts] == ["category_trend.png"]
    # Independent check against the reference revenue implementation (computed on the host).
    df = pd.read_csv(dataset_dir / "sales_2026.csv").drop_duplicates()
    df["revenue"] = compute_revenue(df, detect_sales_schema(df))
    month = pd.to_datetime(df["order_date"]).dt.strftime("%Y-%m")
    assert art.results["metrics"]["revenue_usd_2026_08"] == pytest.approx(round(df.loc[month == "2026-08", "revenue"].sum(), 2))
    assert art.results["metrics"]["revenue_usd_2026_09"] == pytest.approx(round(df.loc[month == "2026-09", "revenue"].sum(), 2))


@pytest.mark.docker
def test_execution_error_captured(docker_sandbox_factory, dataset_dir, tmp_path):
    code = REFERENCE.replace('df["unit_price"]', 'df["price"]')
    job = prepare_job(code, dataset_dir, tmp_path / "job")
    res = docker_sandbox_factory().run(job)
    assert res.exit_code == 1 and not res.succeeded
    assert "KeyError" in res.stderr and "price" in res.stderr and "/workspace/analysis.py" in res.stderr


@pytest.mark.docker
def test_timeout_kills_container(docker_sandbox_factory, dataset_dir, tmp_path):
    job = prepare_job("while True:\n    pass\n", dataset_dir, tmp_path / "job")
    res = docker_sandbox_factory(timeout_s=5).run(job)
    assert res.timed_out and not res.succeeded and "time limit" in res.stderr
    assert res.duration_s < 30


@pytest.mark.docker
def test_memory_limit_enforced(docker_sandbox_factory, dataset_dir, tmp_path):
    job = prepare_job("x = bytearray(1024 * 1024 * 1024)\nprint('allocated')\n", dataset_dir, tmp_path / "job")
    res = docker_sandbox_factory(memory="256m").run(job)
    assert not res.succeeded and "allocated" not in res.stdout
    assert res.oom_killed or "MemoryError" in res.stderr


@pytest.mark.docker
def test_analysis_is_reproducible(docker_sandbox_factory, dataset_dir, tmp_path):
    sb = docker_sandbox_factory()
    outs = []
    for i in range(2):
        job = prepare_job(REFERENCE, dataset_dir, tmp_path / f"job{i}")
        res = sb.run(job)
        assert res.succeeded
        outs.append(((job.output_dir / "results.json").read_bytes(), res.stdout))
    assert outs[0] == outs[1]


@pytest.mark.docker
def test_containers_are_cleaned_up(docker_sandbox_factory, dataset_dir, tmp_path):
    sb = docker_sandbox_factory(timeout_s=5)
    for i, code in enumerate(["print(1)", "raise SystemExit(3)", "while True: pass"]):
        sb.run(prepare_job(code, dataset_dir, tmp_path / f"j{i}"))
    left = sb.client.containers.list(all=True, filters={"label": "datapilot.sandbox"})
    assert left == []


@pytest.mark.docker
async def test_executor_agent_end_to_end_in_docker(docker_sandbox_factory, dataset_dir, tmp_path):
    records = []
    ex = SandboxCodeExecutor(docker_sandbox_factory(), dataset_dir, tmp_path / "run", max_attempts=3,
                             on_execution=lambda r, d: records.append(r))
    agent = create_executor_agent(ex)
    bad = REFERENCE.replace('df["unit_price"]', 'df["price"]')
    r1 = await agent.on_messages([TextMessage(content=f"```python\n{bad}\n```", source="Coder")],
                                 CancellationToken())
    # CodeExecutorAgent prefixes non-zero exits ("The script ran, then exited with an error...");
    # our full report incl. traceback follows, which is what the Coder reads.
    t1 = r1.chat_message.to_text()
    assert FAILURE_MARKER in t1 and "KeyError: 'price'" in t1 and "/workspace/analysis.py" in t1
    r2 = await agent.on_messages([TextMessage(content=f"FIX: column\n```python\n{REFERENCE}\n```", source="Coder")],
                                 CancellationToken())
    text = r2.chat_message.to_text()
    assert text.startswith(SUCCESS_MARKER) and "revenue_usd_2026_09" in text and "category_trend.png" in text
    assert [r.succeeded for r in records] == [False, True]


# ============================================================================= runner service
@pytest.fixture
def runner_client(tmp_path, docker_sandbox_factory):
    from fastapi.testclient import TestClient
    from sandbox.runner_service import create_app
    app = create_app(token=TOKEN, root=tmp_path, image="datapilot-sandbox:latest",
                     limits=docker_sandbox_factory().limits, max_concurrent=1)
    return TestClient(app)


def test_runner_requires_strong_token(tmp_path):
    from sandbox.runner_service import create_app
    with pytest.raises(RuntimeError):
        create_app(token="short", root=tmp_path)


@pytest.mark.docker
def test_runner_auth_and_path_checks(runner_client, tmp_path, dataset_dir):
    job = prepare_job("print('hello')", dataset_dir, tmp_path / "job")
    body = {"dataset_dir": str(dataset_dir), "job_dir": str(job.job_dir)}
    assert runner_client.post("/run", json=body).status_code == 401
    assert runner_client.post("/run", json=body, headers={"Authorization": "Bearer wrong"}).status_code == 401
    outside = {"dataset_dir": str(dataset_dir), "job_dir": str(tmp_path.parent)}
    r = runner_client.post("/run", json=outside, headers={"Authorization": f"Bearer {TOKEN}"})
    assert r.status_code == 400 and "outside" in r.json()["detail"]


@pytest.mark.docker
def test_runner_executes_job(runner_client, tmp_path, dataset_dir):
    assert runner_client.get("/health").json() == {"status": "ok"}
    job = prepare_job("print('hello from sandbox')\nraise SystemExit(0)", dataset_dir, tmp_path / "job")
    r = runner_client.post("/run", headers={"Authorization": f"Bearer {TOKEN}"},
                           json={"dataset_dir": str(dataset_dir), "job_dir": str(job.job_dir)})
    assert r.status_code == 200
    assert r.json()["exit_code"] == 0 and "hello from sandbox" in r.json()["stdout"]


def test_collect_artifacts_rejects_undecodable_png(tmp_path):
    (tmp_path / "charts").mkdir()
    (tmp_path / "results.json").write_text("{}")
    (tmp_path / "charts" / "fake.png").write_bytes(PNG_MAGIC + b"not really an image")
    (tmp_path / "charts" / "truncated.png").write_bytes(TINY_PNG[: len(TINY_PNG) // 2])
    (tmp_path / "charts" / "ok.png").write_bytes(TINY_PNG)
    art = collect_artifacts(tmp_path)
    assert [p.name for p in art.charts] == ["ok.png"]
    assert sum("not a valid PNG" in r for r in art.rejected) == 2


def test_optional_runtime_is_passed_to_docker(tmp_path):
    """SANDBOX_RUNTIME=runsc (gVisor) must reach containers.create; default must not set a runtime."""
    from core.sandbox import DockerSandbox, SandboxLimits

    class FakeContainer:
        attrs = {"State": {"OOMKilled": False}}
        def start(self): pass
        def wait(self, timeout=None): return {"StatusCode": 0}
        def reload(self): pass
        def logs(self, stdout=True, stderr=False): return b""
        def remove(self, force=False): pass

    class FakeClient:
        def __init__(self): self.kwargs = None
        class images:
            @staticmethod
            def get(name): return object()
        @property
        def containers(self):
            outer = self
            class C:
                @staticmethod
                def create(image, **kw):
                    outer.kwargs = kw
                    return FakeContainer()
            return C

    for runtime, expected in (("runsc", "runsc"), (None, None)):
        sb = DockerSandbox("img", SandboxLimits(runtime=runtime))
        sb._client = FakeClient()
        job = prepare_job("print(1)", tmp_path, tmp_path / f"job_{runtime}")
        sb.run(job)
        assert sb._client.kwargs.get("runtime") == expected
        assert sb._client.kwargs["network_mode"] == "none" and sb._client.kwargs["read_only"] is True


def test_runner_repairs_data_folder_ownership(tmp_path):
    """Docker recreates a missing bind folder as root:root; the runner must hand it back to the app user."""
    import os
    from sandbox.runner_service import prepare_data_root
    root = tmp_path / "outputs"
    prepare_data_root(root, app_uid=12345)
    assert (root / "sessions").is_dir()
    if hasattr(os, "geteuid") and os.geteuid() == 0:   # in the Linux test container we are root
        assert root.stat().st_uid == 12345 and (root / "sessions").stat().st_uid == 12345
