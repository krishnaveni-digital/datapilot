"""Coder agent: analysis plan -> complete Python script; repairs code on errors/feedback.

The agent is a standard AutoGen `AssistantAgent`. Self-correction is driven by
the conversation: the Executor's stderr (or a validation failure, or Reviewer
FEEDBACK) is the next message the Coder sees, and its prompt requires a
`FIX: <root cause>` line plus the full corrected script.
"""
from __future__ import annotations

import re

from autogen_agentchat.agents import AssistantAgent
from autogen_core.models import ChatCompletionClient

from agents.prompting import bounded_context, load_prompt

CODER_NAME = "Coder"
_PY_TAGS = {"python", "py", "python3"}
# Matches "FIX: ...", "**FIX:** ...", "**FIX**: ..."
_FIX = re.compile(r"^\s*\**\s*FIX\s*\**\s*:\s*\**\s*(.+)$", re.I | re.M)


def create_coder(model_client: ChatCompletionClient) -> AssistantAgent:
    return AssistantAgent(
        name=CODER_NAME,
        description="Writes and repairs the pandas/matplotlib analysis script.",
        model_client=model_client,
        system_message=load_prompt("coder_prompt"),
        model_client_stream=False,
        model_context=bounded_context(),
    )


def fenced_blocks(text: str) -> list[tuple[str, str]]:
    """Parse markdown fences line by line -> [(language_tag, body)]. Unclosed fences are dropped."""
    blocks: list[tuple[str, str]] = []
    lang: str | None = None
    buf: list[str] = []
    for line in (text or "").splitlines():
        stripped = line.strip()
        if lang is None:
            if stripped.startswith("```"):
                lang, buf = stripped[3:].strip().lower(), []
        elif stripped == "```":
            blocks.append((lang, "\n".join(buf)))
            lang = None
        else:
            buf.append(line)
    return blocks


def extract_code(text: str) -> str | None:
    """Return the last python-tagged fenced block (else the last untagged one); None if absent.

    Blocks tagged with another language (```sh, ```json, ```text) are ignored.
    """
    blocks = fenced_blocks(text)
    candidates = [b for lang, b in blocks if lang in _PY_TAGS] or [b for lang, b in blocks if lang == ""]
    code = candidates[-1].strip("\n") if candidates else None
    return code if code and code.strip() else None


def extract_fix_note(text: str) -> str | None:
    m = _FIX.search(text or "")
    return m.group(1).strip() if m else None
