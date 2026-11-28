import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SAMPLE_CSV = ROOT / "sample_data" / "sales_2026.csv"


@pytest.fixture
def sample_csv_path() -> Path:
    return SAMPLE_CSV


# ----------------------------------------------------------------------------- Docker sandbox fixtures
import shutil  # noqa: E402

SANDBOX_IMAGE = "datapilot-sandbox:latest"


@pytest.fixture(scope="session")
def docker_sandbox_factory():
    """Returns a factory for DockerSandbox; skips when Docker or the image is unavailable."""
    from core.sandbox import DockerSandbox, SandboxLimits, SandboxUnavailable
    probe = DockerSandbox(SANDBOX_IMAGE, SandboxLimits())
    try:
        probe.check()
    except SandboxUnavailable as exc:
        pytest.skip(f"Docker sandbox unavailable: {exc}")

    def make(**limit_overrides):
        return DockerSandbox(SANDBOX_IMAGE, SandboxLimits(**{"timeout_s": 60, **limit_overrides}))
    return make


@pytest.fixture
def dataset_dir(tmp_path):
    d = tmp_path / "input"
    d.mkdir()
    shutil.copy(SAMPLE_CSV, d / SAMPLE_CSV.name)
    return d


@pytest.fixture(autouse=True)
def _isolate_real_api_key(request, monkeypatch, tmp_path_factory):
    """Offline tests must never pick up the developer's real key file; live `llm` tests do."""
    if request.node.get_closest_marker("llm") is None:
        missing = tmp_path_factory.getbasetemp() / "no_such_key_file.txt"
        monkeypatch.setenv("OPENAI_API_KEY_FILE", str(missing))



def _tiny_png() -> bytes:
    import io
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (4, 3), (67, 56, 202)).save(buf, format="PNG")
    return buf.getvalue()


TINY_PNG = _tiny_png()   # real, decodable PNG for test sandboxes (never executes code)
