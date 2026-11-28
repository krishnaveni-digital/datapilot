"""sandbox-runner: the ONLY component with Docker Engine access (production / Compose).

    Streamlit app --(HTTP + bearer token, internal network)--> runner --(docker.sock)--> sandbox containers

Security properties
- Not published to the internet (Compose: internal network only, no `ports:`).
- Bearer-token auth (constant-time comparison); runs only the fixed sandbox image.
- Resource limits come from the runner's own environment - clients cannot raise them.
- Only paths inside SANDBOX_ROOT (the volume shared with the app) are accepted.
- Never receives LLM API keys. Concurrency is capped to protect the host.

Run:  uvicorn sandbox.runner_service:app --host 0.0.0.0 --port 8800
"""
from __future__ import annotations

import asyncio
import hmac
import os
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel

from core.sandbox import DockerSandbox, SandboxJob, SandboxLimits, SandboxUnavailable
from utils.logging_config import get_logger, setup_logging

setup_logging(os.getenv("LOG_LEVEL", "INFO"))
log = get_logger("datapilot.runner")


class RunRequest(BaseModel):
    dataset_dir: str
    job_dir: str


def _env_limits() -> SandboxLimits:
    return SandboxLimits(
        timeout_s=int(os.getenv("EXECUTION_TIMEOUT", "60")),
        memory=os.getenv("SANDBOX_MEMORY_LIMIT", "512m"),
        cpus=float(os.getenv("SANDBOX_CPU_LIMIT", "1.0")),
        pids=int(os.getenv("SANDBOX_PIDS_LIMIT", "128")),
        max_output_mb=int(os.getenv("SANDBOX_MAX_OUTPUT_MB", "100")),
        runtime=os.getenv("SANDBOX_RUNTIME") or None,   # "runsc" = gVisor (see docs/DEPLOYMENT_HOSTINGER.md)
    )


def prepare_data_root(root: Path, app_uid: int) -> None:
    """Self-healing data folder. If Docker had to (re)create the shared bind-mount folder it is owned by root,
    and the non-root app could not write to it. The runner restarts together with Docker, so it fixes the
    ownership of the top-level folders on every start (needs only CAP_CHOWN; never recursive)."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "sessions").mkdir(exist_ok=True)
    if not hasattr(os, "geteuid") or os.geteuid() != 0:
        return
    for d in (root, root / "sessions"):
        st = d.stat()
        if st.st_uid != app_uid:
            os.chown(d, app_uid, app_uid)
            log.info("data folder %s: ownership set to uid %d", d, app_uid)


def create_app(*, token: str | None = None, root: Path | None = None,
               image: str | None = None, limits: SandboxLimits | None = None,
               max_concurrent: int | None = None) -> FastAPI:
    token = token if token is not None else os.getenv("SANDBOX_RUNNER_TOKEN", "")
    if not token or len(token) < 32:
        raise RuntimeError("SANDBOX_RUNNER_TOKEN must be set (>= 32 characters).")
    root = (root or Path(os.getenv("SANDBOX_ROOT", "/srv/datapilot/outputs"))).resolve()
    prepare_data_root(root, int(os.getenv("DATAPILOT_APP_UID", "10000")))
    sandbox = DockerSandbox(image or os.getenv("SANDBOX_IMAGE", "datapilot-sandbox:latest"),
                            limits or _env_limits(), allowed_root=root)
    sem = asyncio.Semaphore(max_concurrent or int(os.getenv("SANDBOX_MAX_CONCURRENT", "2")))
    api = FastAPI(title="DataPilot sandbox runner", docs_url=None, redoc_url=None, openapi_url=None)

    def auth(authorization: str = Header(default="")) -> None:
        supplied = authorization.removeprefix("Bearer ").strip()
        if not hmac.compare_digest(supplied.encode(), token.encode()):
            raise HTTPException(status_code=401, detail="unauthorized")

    @api.get("/health")
    def health() -> dict:
        try:
            sandbox.check()
        except SandboxUnavailable as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        return {"status": "ok"}

    @api.post("/run", dependencies=[Depends(auth)])
    async def run(req: RunRequest) -> dict:
        job = SandboxJob(dataset_dir=Path(req.dataset_dir), job_dir=Path(req.job_dir))
        try:
            sandbox._check_paths(job)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not job.script_path.is_file():
            raise HTTPException(status_code=400, detail="job has no workspace/analysis.py")
        async with sem:
            try:
                result = await asyncio.to_thread(sandbox.run, job)
            except SandboxUnavailable as exc:
                raise HTTPException(status_code=503, detail=str(exc)) from exc
        log.info("job %s exit=%s %.2fs timeout=%s", job.job_dir.name, result.exit_code,
                 result.duration_s, result.timed_out)
        return result.to_dict()

    return api


if os.getenv("SANDBOX_RUNNER_TOKEN"):
    app = create_app()
