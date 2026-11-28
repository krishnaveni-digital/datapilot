"""Prompt loading and the shared task message every agent sees."""
from __future__ import annotations

from functools import lru_cache

from autogen_core.model_context import HeadAndTailChatCompletionContext

from config import PROJECT_ROOT
from core.data_profiler import DatasetProfile

PROMPTS_DIR = PROJECT_ROOT / "prompts"

# Paths *inside* the sandbox container (see sandbox/). The host paths are never shown to the LLM.
SANDBOX_DATA_DIR = "/data"
SANDBOX_OUTPUT_DIR = "/output"


@lru_cache(maxsize=None)
def load_prompt(name: str) -> str:
    path = PROMPTS_DIR / f"{name}.txt"
    return path.read_text(encoding="utf-8").strip()


def build_task_message(question: str, profile: DatasetProfile, *,
                       previous_questions: list[tuple[str, str]] | None = None) -> str:
    """The opening message of a run: question + dataset profile + sandbox contract.

    `previous_questions` is [(question, short answer)] from earlier approved runs
    in the same session, so follow-ups can refer to them without re-sending data.
    """
    parts = [f"USER QUESTION:\n{question.strip()}", "", "DATASET PROFILE:", profile.to_prompt_text(), ""]
    parts += [
        "EXECUTION ENVIRONMENT (for the Coder):",
        f"- Dataset file: {SANDBOX_DATA_DIR}/{profile.filename} (read-only)",
        f"- Save charts to: {SANDBOX_OUTPUT_DIR}/charts/<name>.png",
        f"- Save machine-readable results to: {SANDBOX_OUTPUT_DIR}/results.json",
        "- Python 3.12 with pandas, numpy and matplotlib only. No network access. No other packages.",
    ]
    if previous_questions:
        parts += ["", "EARLIER QUESTIONS IN THIS SESSION (for context):"]
        parts += [f"- Q: {q}\n  A: {a}" for q, a in previous_questions[-5:]]
    return "\n".join(parts)


# Agent memory: keep the FIRST message (question + dataset profile + sandbox contract) and the most recent
# messages. One question uses <= MAX_AGENT_MESSAGES, so the current question is always fully visible, while
# follow-ups in a long session do not keep growing the prompt (cost control).
MEMORY_TAIL_MESSAGES = 12


def bounded_context() -> HeadAndTailChatCompletionContext:
    return HeadAndTailChatCompletionContext(head_size=1, tail_size=MEMORY_TAIL_MESSAGES)
