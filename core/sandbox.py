"""Docker sandbox for AI-generated code.

Two backends with the same interface:

* `DockerSandbox`  - talks to the Docker Engine directly. Used for local
  development (SANDBOX_MODE=local) and *inside* the sandbox-runner service.
* `RemoteSandbox`  - HTTP client for the sandbox-runner service
  (SANDBOX_MODE=remote, Docker Compose / VPS). The Streamlit app container then
  needs NO Docker socket.

Each execution gets a fresh container:
  --network none  --read-only  --cap-drop ALL  --security-opt no-new-privileges
  --user 10001:10001  --memory=<limit> (no swap)  --cpus=<limit>  --pids-limit
  tmpfs /tmp (noexec)  mounts: /data (ro) /workspace (ro) /output (rw)
  wall-clock timeout -> kill;  container always removed afterwards.
No host environment variables are passed in, so the sandbox never sees secrets.

Job directory layout (on the host / shared volume):
    <job_dir>/workspace/analysis.py
    <job_dir>/output/{results.json, charts/*.png}
"""
from __future__ import annotations

import json
import os
import shutil
import stat
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Protocol

from config import Settings, get_settings
from utils.logging_config import get_logger

log = get_logger(__name__)

SANDBOX_UID = 10001
CONTAINER_LABEL = "datapilot.sandbox"
MAX_LOG_CHARS = 20_000
MAX_RESULTS_BYTES = 2 * 1024 * 1024
MAX_CHART_BYTES = 10 * 1024 * 1024
MAX_CHARTS = 12
MAX_CHART_META_BYTES = 256 * 1024
CHART_META_FILE = ".chart_meta.jsonl"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


class SandboxUnavailable(RuntimeError):
    """Infrastructure problem (Docker down, image missing, runner unreachable). User-facing message."""


@dataclass
class SandboxLimits:
    timeout_s: int = 60
    memory: str = "512m"
    cpus: float = 1.0
    pids: int = 128
    tmpfs_mb: int = 64
    max_output_mb: int = 100   # total size of /output (charts + results) per execution
    runtime: str | None = None  # optional OCI runtime, e.g. "runsc" (gVisor) for a user-space kernel

    @classmethod
    def from_settings(cls, s: Settings) -> "SandboxLimits":
        return cls(timeout_s=s.execution_timeout, memory=s.sandbox_memory_limit, cpus=s.sandbox_cpu_limit)


@dataclass
class SandboxJob:
    dataset_dir: Path
    job_dir: Path

    @property
    def workspace_dir(self) -> Path:
        return self.job_dir / "workspace"

    @property
    def output_dir(self) -> Path:
        return self.job_dir / "output"

    @property
    def script_path(self) -> Path:
        return self.workspace_dir / "analysis.py"


@dataclass
class SandboxResult:
    exit_code: int
    stdout: str
    stderr: str
    duration_s: float
    timed_out: bool = False
    oom_killed: bool = False

    @property
    def succeeded(self) -> bool:
        return self.exit_code == 0 and not self.timed_out and not self.oom_killed

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Artifacts:
    results: dict | None = None
    results_error: str | None = None
    charts: list[Path] = field(default_factory=list)
    rejected: list[str] = field(default_factory=list)
    chart_meta: list[dict] = field(default_factory=list)  # real titles/labels captured in the sandbox


def prepare_job(code: str, dataset_dir: Path, job_dir: Path) -> SandboxJob:
    """Write the script and create an output dir the (different-uid) sandbox user can write to."""
    job = SandboxJob(dataset_dir=dataset_dir, job_dir=job_dir)
    job.workspace_dir.mkdir(parents=True, exist_ok=True)
    job.output_dir.mkdir(parents=True, exist_ok=True)
    job.script_path.write_text(code, encoding="utf-8")
    os.chmod(job.workspace_dir, 0o755)
    os.chmod(job.script_path, 0o644)
    os.chmod(job.output_dir, 0o777)  # private per-job dir; sandbox runs as uid 10001
    return job


def _dir_size(path: Path, stop_at: int | None = None) -> int:
    """Total bytes of regular files under `path` (never follows symlinks); stops early past `stop_at`."""
    total = 0
    for dirpath, _dirs, files in os.walk(path, followlinks=False):
        for name in files:
            try:
                st = os.lstat(os.path.join(dirpath, name))
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode):
                total += st.st_size
                if stop_at is not None and total >= stop_at:
                    return total
    return total


def _truncate(text: str, limit: int = MAX_LOG_CHARS) -> str:
    if len(text) <= limit:
        return text
    half = limit // 2
    return f"{text[:half]}\n... [{len(text) - limit:,} characters truncated] ...\n{text[-half:]}"


_FILE_ATTRIBUTE_REPARSE_POINT = 0x400


def _is_link_like(p: Path) -> bool:
    """True for symlinks, Windows reparse points, or anything that can't be lstat'ed safely.

    On Windows/Docker Desktop a Linux symlink created in a bind mount appears as a
    WSL reparse point that `stat()` cannot resolve - treat it (and any lstat failure) as hostile.
    """
    try:
        st = os.lstat(p)
    except OSError:
        return True
    if stat.S_ISLNK(st.st_mode):
        return True
    return bool(getattr(st, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT)


def _is_regular_file(p: Path) -> bool:
    try:
        st = os.lstat(p)
    except OSError:
        return False
    return stat.S_ISREG(st.st_mode) and not _is_link_like(p)


MAX_CHART_PIXELS = 40_000_000  # ~ 6300 x 6300; guards against decompression bombs


def _decodes_as_png(p: Path) -> bool:
    """Fully decode the image: a PNG signature alone does not mean the UI can render it."""
    from PIL import Image, UnidentifiedImageError
    try:
        with Image.open(p) as im:
            if im.format != "PNG" or im.width * im.height > MAX_CHART_PIXELS:
                return False
            im.verify()
        with Image.open(p) as im:   # verify() invalidates the object; load pixels to catch truncation
            im.load()
        return True
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
        return False


def _remove_link(p: Path) -> None:
    """Remove the link itself (never its target)."""
    try:
        os.unlink(p)
    except IsADirectoryError:
        os.rmdir(p)
    except OSError:
        try:
            os.rmdir(p)  # Windows directory junction / reparse dir
        except OSError:
            log.warning("could not remove suspicious output entry %s", p)


def collect_artifacts(output_dir: Path) -> Artifacts:
    """Read sandbox outputs defensively.

    The sandbox controls the contents of output_dir, so: never follow symlinks
    (a link to /etc/passwd must not be read by the app), check file types and
    sizes, and only accept results.json + charts/*.png.
    """
    art = Artifacts()
    root = output_dir.resolve()
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        for name in list(dirnames) + filenames:
            p = Path(dirpath) / name
            if _is_link_like(p):
                art.rejected.append(f"{p.relative_to(root).as_posix()} (symlink removed)")
                _remove_link(p)
                if name in dirnames:
                    dirnames.remove(name)
    results = root / "results.json"
    if _is_regular_file(results):
        if results.stat().st_size > MAX_RESULTS_BYTES:
            art.results_error = "results.json is larger than 2 MB."
        else:
            try:
                data = json.loads(results.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    art.results = data
                else:
                    art.results_error = "results.json must contain a JSON object."
            except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                art.results_error = f"results.json is not valid JSON: {exc}"
    else:
        art.results_error = "results.json was not created."

    charts_dir = root / "charts"
    if charts_dir.is_dir() and not _is_link_like(charts_dir):
        for p in sorted(charts_dir.iterdir()):
            if not _is_regular_file(p):
                continue
            if p.suffix.lower() != ".png":
                art.rejected.append(f"charts/{p.name} (not a .png)")
                continue
            size = p.stat().st_size
            with p.open("rb") as fh:
                magic = fh.read(8)
            if magic != PNG_MAGIC or not _decodes_as_png(p):
                art.rejected.append(f"charts/{p.name} (not a valid PNG)")
            elif size > MAX_CHART_BYTES:
                art.rejected.append(f"charts/{p.name} (larger than 10 MB)")
            elif len(art.charts) >= MAX_CHARTS:
                art.rejected.append(f"charts/{p.name} (more than {MAX_CHARTS} charts)")
            else:
                art.charts.append(p)

    meta = root / CHART_META_FILE
    if _is_regular_file(meta) and meta.stat().st_size <= MAX_CHART_META_BYTES:
        accepted = {p.name for p in art.charts}
        latest: dict[str, dict] = {}
        for line in meta.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(rec, dict) and rec.get("file") in accepted:
                latest[rec["file"]] = rec  # a chart saved twice: keep the last version
        art.chart_meta = [latest[n] for n in sorted(latest)]
    return art


class Sandbox(Protocol):
    def run(self, job: SandboxJob) -> SandboxResult: ...
    def check(self) -> None: ...


class DockerSandbox:
    def __init__(self, image: str, limits: SandboxLimits, allowed_root: Path | None = None) -> None:
        self.image, self.limits = image, limits
        self.allowed_root = allowed_root.resolve() if allowed_root else None
        self._client = None

    @property
    def client(self):
        if self._client is None:
            import docker  # imported lazily: the app container in remote mode doesn't need it
            try:
                self._client = docker.from_env(timeout=30)
                self._client.ping()
            except Exception as exc:  # docker raises several unrelated types when the daemon is down
                self._client = None
                raise SandboxUnavailable(f"Docker is not reachable: {exc}") from exc
        return self._client

    def check(self) -> None:
        import docker
        try:
            self.client.images.get(self.image)
        except docker.errors.ImageNotFound as exc:
            raise SandboxUnavailable(
                f"Sandbox image '{self.image}' not found. Build it: docker build -t {self.image} sandbox/") from exc

    def _check_paths(self, job: SandboxJob) -> None:
        if self.allowed_root is None:
            return
        for p in (job.dataset_dir, job.job_dir):
            rp = p.resolve()
            if rp != self.allowed_root and self.allowed_root not in rp.parents:
                raise ValueError(f"path outside the allowed sandbox root: {p}")

    def run(self, job: SandboxJob) -> SandboxResult:
        import docker
        import requests

        self._check_paths(job)
        if not job.script_path.is_file():
            raise ValueError("job has no workspace/analysis.py")
        self.check()
        lim = self.limits
        container = None
        start = time.monotonic()
        timed_out = False
        try:
            container = self.client.containers.create(
                self.image,
                command=["/workspace/analysis.py"],
                user=f"{SANDBOX_UID}:{SANDBOX_UID}",
                network_mode="none",
                read_only=True,
                mem_limit=lim.memory,
                memswap_limit=lim.memory,       # no swap
                nano_cpus=int(lim.cpus * 1e9),
                pids_limit=lim.pids,
                cap_drop=["ALL"],
                security_opt=["no-new-privileges:true"],
                ipc_mode="private",
                tmpfs={"/tmp": f"size={lim.tmpfs_mb}m,mode=1777,noexec,nosuid,nodev"},
                volumes={
                    str(job.dataset_dir.resolve()): {"bind": "/data", "mode": "ro"},
                    str(job.workspace_dir.resolve()): {"bind": "/workspace", "mode": "ro"},
                    str(job.output_dir.resolve()): {"bind": "/output", "mode": "rw"},
                },
                environment={},                 # nothing from the host - no secrets
                labels={CONTAINER_LABEL: "1"},
                **({"runtime": lim.runtime} if lim.runtime else {}),
                detach=True, stdin_open=False, tty=False,
            )
            container.start()
            output_exceeded = False
            exit_code = None
            # Wait in short slices so a watchdog can stop a script that floods /output (disk exhaustion):
            # per-file size is capped by rlimit in the container, the TOTAL is enforced here.
            while exit_code is None:
                remaining = lim.timeout_s - (time.monotonic() - start)
                if remaining <= 0:
                    timed_out = True
                    break
                try:
                    status = container.wait(timeout=min(0.25, remaining))
                    exit_code = int(status.get("StatusCode", 1))
                except (requests.exceptions.ReadTimeout, requests.exceptions.ConnectionError):
                    if _dir_size(job.output_dir, stop_at=lim.max_output_mb * 1024 * 1024 + 1) > \
                            lim.max_output_mb * 1024 * 1024:
                        output_exceeded = True
                        break
            if exit_code is None:
                container.kill()
                container.wait(timeout=15)
                exit_code = 124 if timed_out else 125
            duration = time.monotonic() - start
            container.reload()
            oom = bool(container.attrs.get("State", {}).get("OOMKilled"))
            stdout = container.logs(stdout=True, stderr=False).decode("utf-8", "replace")
            stderr = container.logs(stdout=False, stderr=True).decode("utf-8", "replace")
            if timed_out:
                stderr += f"\nTimeoutError: execution exceeded the {lim.timeout_s}s time limit and was stopped."
            # Whatever stopped the script (watchdog, memory limit, timeout, normal exit): never keep an
            # oversized /output on disk.
            limit_bytes = lim.max_output_mb * 1024 * 1024
            if not output_exceeded and _dir_size(job.output_dir, stop_at=limit_bytes + 1) > limit_bytes:
                output_exceeded = True
                if exit_code == 0:
                    exit_code = 125
            if output_exceeded:
                stderr += (f"\nOSError: the script wrote more than {lim.max_output_mb} MB to /output and was stopped. "
                           "Save only the charts and results.json.")
                shutil.rmtree(job.output_dir, ignore_errors=True)
                job.output_dir.mkdir(parents=True, exist_ok=True)
            if not output_exceeded and (oom or exit_code == 137 and not timed_out):
                oom = True
                stderr += f"\nMemoryError: the script exceeded the sandbox memory limit ({lim.memory}) and was killed."
            return SandboxResult(exit_code=exit_code, stdout=_truncate(stdout), stderr=_truncate(stderr),
                                 duration_s=round(duration, 2), timed_out=timed_out, oom_killed=oom)
        except docker.errors.APIError as exc:
            raise SandboxUnavailable(f"Docker failed to run the sandbox: {exc.explanation or exc}") from exc
        finally:
            if container is not None:
                try:
                    container.remove(force=True)
                except docker.errors.NotFound:
                    pass


class RemoteSandbox:
    """Client for sandbox/runner_service.py. Paths are on a volume shared by app and runner."""

    def __init__(self, base_url: str, token: str, timeout_s: int) -> None:
        self.base_url, self.token, self.timeout_s = base_url.rstrip("/"), token, timeout_s

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.token}"}

    def check(self) -> None:
        import httpx
        try:
            r = httpx.get(f"{self.base_url}/health", timeout=10)
            r.raise_for_status()
        except httpx.HTTPError as exc:
            raise SandboxUnavailable(f"Sandbox runner unreachable at {self.base_url}: {exc}") from exc

    def run(self, job: SandboxJob) -> SandboxResult:
        import httpx
        try:
            r = httpx.post(f"{self.base_url}/run", headers=self._headers(), timeout=self.timeout_s + 60,
                           json={"dataset_dir": str(job.dataset_dir), "job_dir": str(job.job_dir)})
        except httpx.HTTPError as exc:
            raise SandboxUnavailable(f"Sandbox runner request failed: {exc}") from exc
        if r.status_code != 200:
            raise SandboxUnavailable(f"Sandbox runner error {r.status_code}: {r.text[:300]}")
        return SandboxResult(**r.json())


def get_sandbox(settings: Settings | None = None) -> Sandbox:
    s = settings or get_settings()
    limits = SandboxLimits.from_settings(s)
    if s.sandbox_mode == "remote":
        if s.sandbox_runner_token is None:
            raise SandboxUnavailable("SANDBOX_RUNNER_TOKEN must be set when SANDBOX_MODE=remote.")
        return RemoteSandbox(s.sandbox_runner_url, s.sandbox_runner_token.get_secret_value(), limits.timeout_s)
    return DockerSandbox(s.sandbox_image, limits)
