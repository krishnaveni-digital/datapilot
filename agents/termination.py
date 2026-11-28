"""Custom AutoGen termination conditions used alongside the built-in ones.

Why these exist
---------------
DataPilot nests a Coder<->Executor RoundRobinGroupChat (the self-correction
loop) inside the outer RoundRobinGroupChat [Planner, CodingTeam, Reviewer].
AutoGen only evaluates the OUTER termination condition after the inner team
finishes its turn, so a plain MaxMessageTermination(12) on the outer team can be
overshot while the inner loop is running. `SharedMessageBudget` fixes that: one
budget object counts every message once (deduplicated by message id) no matter
which team sees it, and is attached to BOTH teams.

`ExecutorStatusTermination` stops on the Executor's *authoritative* status
(SandboxCodeExecutor.last_status) instead of searching message text - a script
that prints "EXECUTION SUCCEEDED" and then crashes must not end the loop.
"""
from __future__ import annotations

from collections.abc import Sequence

from autogen_agentchat.base import TerminatedException, TerminationCondition
from autogen_agentchat.messages import BaseAgentEvent, BaseChatMessage, StopMessage

from agents.executor import EXECUTOR_NAME, SandboxCodeExecutor


class SharedMessageBudget:
    """A message counter shared by several termination conditions (one per team)."""

    def __init__(self, max_messages: int) -> None:
        self.max_messages = max_messages
        self._seen: set[str] = set()

    def add(self, messages: Sequence[BaseAgentEvent | BaseChatMessage]) -> None:
        for m in messages:
            if isinstance(m, BaseChatMessage):
                self._seen.add(m.id)

    @property
    def used(self) -> int:
        return len(self._seen)

    @property
    def exhausted(self) -> bool:
        return self.used >= self.max_messages

    def reset(self) -> None:
        self._seen.clear()


class BudgetTermination(TerminationCondition):
    """Terminates its team when the shared budget is exhausted.

    `owner=True` for the outer team's instance: only the owner clears the shared
    count on reset (the inner team is reset after every one of its turns).
    """

    def __init__(self, budget: SharedMessageBudget, *, owner: bool) -> None:
        self.budget, self.owner = budget, owner
        self._terminated = False

    @property
    def terminated(self) -> bool:
        return self._terminated

    async def __call__(self, messages: Sequence[BaseAgentEvent | BaseChatMessage]) -> StopMessage | None:
        if self._terminated:
            raise TerminatedException("Termination condition has already been reached")
        self.budget.add(messages)
        if self.budget.exhausted:
            self._terminated = True
            return StopMessage(content=f"Message limit reached: {self.budget.used}/{self.budget.max_messages} "
                                       "messages used.", source="BudgetTermination")
        return None

    async def reset(self) -> None:
        self._terminated = False
        if self.owner:
            self.budget.reset()


class ExecutorStatusTermination(TerminationCondition):
    """Terminate when the Executor's last execution ended in one of `statuses`."""

    def __init__(self, executor: SandboxCodeExecutor, statuses: set[str], label: str) -> None:
        self.executor, self.statuses, self.label = executor, statuses, label
        self._terminated = False

    @property
    def terminated(self) -> bool:
        return self._terminated

    async def __call__(self, messages: Sequence[BaseAgentEvent | BaseChatMessage]) -> StopMessage | None:
        if self._terminated:
            raise TerminatedException("Termination condition has already been reached")
        from_executor = any(isinstance(m, BaseChatMessage) and m.source == EXECUTOR_NAME for m in messages)
        if from_executor and self.executor.last_status in self.statuses:
            self._terminated = True
            return StopMessage(content=f"{self.label} (executor status: {self.executor.last_status})",
                               source="ExecutorStatusTermination")
        return None

    async def reset(self) -> None:
        self._terminated = False
