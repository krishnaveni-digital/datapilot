"""UserProxy agent: represents the human in the workflow - without terminal input().

`HumanGate` bridges AutoGen's `UserProxyAgent.input_func` to the UI. The agent
workflow awaits the gate inside its event loop; the Streamlit app (a different
thread) resolves it with `approve()`, `request_changes()` or `cancel()`. The
human's decision becomes a real `TextMessage` from "UserProxy" that is fed back
into the same AutoGen team (change requests) - so the human is a genuine
participant in the conversation, not a flag the UI flips.
"""
from __future__ import annotations

import asyncio
import re
import threading
from dataclasses import dataclass
from typing import Literal

from autogen_agentchat.agents import UserProxyAgent
from autogen_core import CancellationToken

from agents.prompting import PROMPTS_DIR
from core.models import FinalAnswer

USER_PROXY_NAME = "UserProxy"
APPROVE_TOKEN = "APPROVE"
CHANGES_PREFIX = "CHANGES:"
CANCEL_TOKEN = "CANCEL"


# ----------------------------------------------------------------------------- templates
def _templates() -> dict[str, str]:
    text = (PROMPTS_DIR / "user_proxy_prompt.txt").read_text(encoding="utf-8")
    parts = re.split(r"^\[([A-Z_]+)\]\s*$", text, flags=re.M)
    return {parts[i]: parts[i + 1].strip() for i in range(1, len(parts) - 1, 2)}


def approval_request_message(question: str, answer: FinalAnswer) -> str:
    findings = "\n".join(f"- {f}" for f in answer.key_findings) or "- (none)"
    return _templates()["APPROVAL_REQUEST"].format(question=question, direct_answer=answer.direct_answer,
                                                   findings=findings)


def change_request_message(question: str, feedback: str) -> str:
    return _templates()["CHANGE_REQUEST"].format(question=question, feedback=feedback.strip())


def follow_up_message(question: str, previous: list[tuple[str, str]]) -> str:
    prev = "\n".join(f"- Q: {q}\n  A: {a}" for q, a in previous[-5:]) or "- (none yet)"
    return _templates()["FOLLOW_UP"].format(question=question.strip(), previous=prev)


# ----------------------------------------------------------------------------- decisions
@dataclass
class HumanDecision:
    kind: Literal["approve", "changes", "cancel"]
    feedback: str = ""


def parse_human_decision(text: str) -> HumanDecision:
    t = (text or "").strip()
    if t.upper() == APPROVE_TOKEN:
        return HumanDecision("approve")
    if t.upper().startswith(CHANGES_PREFIX):
        fb = t[len(CHANGES_PREFIX):].strip()
        if fb:
            return HumanDecision("changes", fb)
    if t.upper() == CANCEL_TOKEN:
        return HumanDecision("cancel")
    # Anything else is treated as a change request worded freely, never as approval.
    return HumanDecision("changes", t) if t else HumanDecision("cancel")


class HumanGate:
    """Thread-safe hand-off between the UI thread and the agent event loop."""

    def __init__(self, timeout_s: float | None = None) -> None:
        self.timeout_s = timeout_s  # no decision within this time -> treated as CANCEL
        self._lock = threading.Lock()
        self._future: asyncio.Future[str] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self.prompt: str | None = None

    @property
    def waiting(self) -> bool:
        with self._lock:
            return self._future is not None and not self._future.done()

    async def input_func(self, prompt: str, cancellation_token: CancellationToken | None = None) -> str:
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[str] = loop.create_future()
        with self._lock:
            self._future, self._loop, self.prompt = fut, loop, prompt
        if cancellation_token is not None:
            cancellation_token.add_callback(lambda: loop.call_soon_threadsafe(
                lambda: fut.done() or fut.set_result(CANCEL_TOKEN)))
        try:
            if self.timeout_s is None:
                return await fut
            try:
                return await asyncio.wait_for(fut, self.timeout_s)
            except asyncio.TimeoutError:
                return CANCEL_TOKEN
        finally:
            with self._lock:
                self._future, self._loop, self.prompt = None, None, None

    def _submit(self, text: str) -> bool:
        with self._lock:
            fut, loop = self._future, self._loop
        if fut is None or loop is None or fut.done():
            return False
        loop.call_soon_threadsafe(lambda: fut.done() or fut.set_result(text))
        return True

    def approve(self) -> bool:
        return self._submit(APPROVE_TOKEN)

    def request_changes(self, feedback: str) -> bool:
        feedback = (feedback or "").strip()
        if not feedback:
            raise ValueError("Describe what should be changed.")
        return self._submit(f"{CHANGES_PREFIX} {feedback}")

    def cancel(self) -> bool:
        return self._submit(CANCEL_TOKEN)


def create_user_proxy(gate: HumanGate) -> UserProxyAgent:
    return UserProxyAgent(
        name=USER_PROXY_NAME,
        description="The human business user: approves results, requests changes and asks follow-up questions.",
        input_func=gate.input_func,
    )
