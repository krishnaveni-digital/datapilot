"""Phase 1 smoke tests: environment, configuration, sample data, helpers."""
import logging
import sys

import pandas as pd
import pytest

from config import Settings
from sample_data.generate_sales_data import generate
from utils.helpers import safe_filename
from utils.logging_config import RedactSecretsFilter


def test_python_version():
    assert sys.version_info[:2] in {(3, 11), (3, 12)}


def test_autogen_v04_api_available():
    # Guard against accidentally installing the legacy 0.2 `pyautogen` API.
    from autogen_agentchat.agents import AssistantAgent, CodeExecutorAgent, UserProxyAgent  # noqa: F401
    from autogen_agentchat.conditions import MaxMessageTermination, TextMentionTermination  # noqa: F401
    from autogen_agentchat.teams import RoundRobinGroupChat  # noqa: F401
    from autogen_core.code_executor import CodeExecutor  # noqa: F401


def test_settings_defaults_and_env_override(monkeypatch, tmp_path):
    monkeypatch.setenv("MAX_AGENT_MESSAGES", "12")
    monkeypatch.setenv("EXECUTION_TIMEOUT", "30")
    monkeypatch.setenv("OPENAI_BASE_URL", "")
    s = Settings(_env_file=None, output_dir=tmp_path)
    assert s.max_agent_messages == 12
    assert s.execution_timeout == 30
    assert s.openai_base_url is None
    assert s.max_upload_bytes == s.max_upload_size_mb * 1024 * 1024


def test_settings_rejects_invalid_limits(monkeypatch):
    monkeypatch.setenv("MAX_EXECUTION_ATTEMPTS", "0")
    with pytest.raises(ValueError):
        Settings(_env_file=None)


def test_blank_api_key_counts_as_missing(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "   ")
    assert Settings(_env_file=None).openai_api_key is None


def test_api_key_is_secret(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-abcdefghijklmnopqrstuvwxyz")
    s = Settings(_env_file=None)
    assert "sk-test" not in repr(s)
    assert s.openai_api_key.get_secret_value().startswith("sk-test")


def test_sample_dataset_shape(sample_csv_path):
    df = pd.read_csv(sample_csv_path)
    assert list(df.columns) == ["order_date", "region", "category", "product",
                                "units", "unit_price", "discount"]
    assert len(df) > 5000
    assert df["discount"].dropna().between(0, 1).all()  # decimal fractions
    assert df.duplicated().sum() > 0 and df.isna().sum().sum() > 0


def test_sample_generator_is_deterministic(sample_csv_path):
    regenerated = generate()
    on_disk = pd.read_csv(sample_csv_path)
    pd.testing.assert_frame_equal(
        regenerated.reset_index(drop=True), on_disk, check_dtype=False
    )


@pytest.mark.parametrize("raw,expected", [
    ("../../etc/passwd", "passwd"),
    ("C:\\Users\\x\\sales data.csv", "sales_data.csv"),
    ("", "dataset.csv"),
])
def test_safe_filename(raw, expected):
    assert safe_filename(raw) == expected


def test_log_filter_redacts_secrets():
    rec = logging.LogRecord("t", logging.INFO, "", 0,
                            "key sk-abcdefghijklmnopqrstuv1234 api_key=hunter2", None, None)
    RedactSecretsFilter().filter(rec)
    assert "sk-abcdef" not in rec.msg and "hunter2" not in rec.msg


# ----------------------------------------------------------------------------- API key file
def test_api_key_read_from_separate_file(tmp_path, monkeypatch):
    key_file = tmp_path / "openai_api_key.txt"
    key_file.write_text("\ufeffsk-test-fromfile-abcdefghijklmnop\r\n", encoding="utf-8")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-fromenv-abcdefghijklmnop")
    s = Settings(_env_file=None, openai_api_key_file=key_file)
    assert s.openai_api_key.get_secret_value() == "sk-test-fromfile-abcdefghijklmnop"  # file wins, BOM/newline stripped
    assert "fromfile" not in repr(s) and "fromfile" not in str(s.model_dump())


def test_empty_or_missing_key_file_falls_back_to_env(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-fromenv-abcdefghijklmnop")
    (tmp_path / "empty.txt").write_text("  \n")
    for f in (tmp_path / "empty.txt", tmp_path / "missing.txt"):
        assert Settings(_env_file=None, openai_api_key_file=f).openai_api_key.get_secret_value() \
            .startswith("sk-test-fromenv")


@pytest.mark.parametrize("bad", ["sk-abc123/", "'sk-abc123'", "sk-abc 123", 'sk-abc123"'])
def test_damaged_key_rejected_without_leaking(bad):
    from agents.llm import LLMConfigurationError, check_api_key_format
    with pytest.raises(LLMConfigurationError) as exc:
        check_api_key_format(bad)
    assert "abc123" not in str(exc.value) and "position" in str(exc.value)


def test_key_files_are_git_ignored():
    import subprocess
    from config import PROJECT_ROOT
    for path in ("secrets/openai_api_key.txt", ".env"):
        r = subprocess.run(["git", "check-ignore", "-q", path], cwd=PROJECT_ROOT)
        assert r.returncode == 0, f"{path} is NOT git-ignored"


@pytest.mark.parametrize("content", [
    "sk-test-abcdefghijklmnop", "OPENAI_API_KEY=sk-test-abcdefghijklmnop",
    "OPENAI_API_KEY= sk-test-abcdefghijklmnop\n", 'OPENAI_API_KEY = "sk-test-abcdefghijklmnop"',
    "'sk-test-abcdefghijklmnop'",
])
def test_key_file_accepts_common_paste_forms(tmp_path, content):
    f = tmp_path / "key.txt"
    f.write_text(content, encoding="utf-8")
    s = Settings(_env_file=None, openai_api_key_file=f)
    assert s.openai_api_key.get_secret_value() == "sk-test-abcdefghijklmnop"


def test_unreadable_key_file_does_not_crash(tmp_path, monkeypatch, caplog):
    """A Docker secret owned by root (600) is unreadable for the app user: warn and fall back, never crash."""
    import os
    key_file = tmp_path / "openai_api_key.txt"
    key_file.write_text("sk-test-fromfile-abcdefghijklmnop")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-fromenv-abcdefghijklmnop")
    real_read = type(key_file).read_text

    def deny(self, *a, **k):
        if self == key_file:
            raise PermissionError(13, "Permission denied")
        return real_read(self, *a, **k)
    monkeypatch.setattr(type(key_file), "read_text", deny)
    s = Settings(_env_file=None, openai_api_key_file=key_file)
    assert s.openai_api_key.get_secret_value().startswith("sk-test-fromenv")   # fallback used
    assert "chown 10000:10000" in caplog.text
