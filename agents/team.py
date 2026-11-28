"""Team assembly.

    outer  RoundRobinGroupChat [ Planner , CodingTeam , Reviewer ]
    inner  CodingTeam = RoundRobinGroupChat [ Coder , Executor ]   <- self-correction loop

The inner loop repeats Coder -> Executor until the code runs successfully, the
execution-attempt limit is hit, or the shared message budget is exhausted. Then
the Reviewer checks the real output; FEEDBACK goes back through the Planner
(PLAN UPDATE) to the CodingTeam. Every message from every agent counts toward
one MAX_AGENT_MESSAGES budget (including the user's question).

Termination (outer):
    TextMentionTermination("APPROVED", sources=["Reviewer"])
  | MaxMessageTermination(MAX_AGENT_MESSAGES)
  | BudgetTermination(shared)                    # also attached to the inner team
  | ExecutorStatusTermination({"max_attempts"})
  | ExternalTermination()                        # e.g. Planner needs clarification
"""
from __future__ import annotations

from dataclasses import dataclass

from autogen_agentchat.agents import AssistantAgent, CodeExecutorAgent
from autogen_agentchat.conditions import ExternalTermination, MaxMessageTermination, TextMentionTermination
from autogen_agentchat.teams import RoundRobinGroupChat

from agents.executor import SandboxCodeExecutor
from agents.termination import BudgetTermination, ExecutorStatusTermination, SharedMessageBudget

CODING_TEAM_NAME = "CodingTeam"
APPROVAL_TEXT = "APPROVED"


@dataclass
class AnalysisTeam:
    team: RoundRobinGroupChat
    coding_team: RoundRobinGroupChat
    budget: SharedMessageBudget
    external_stop: ExternalTermination
    reviewer: AssistantAgent | None = None


def build_team(*, planner: AssistantAgent, coder: AssistantAgent, executor_agent: CodeExecutorAgent,
               executor: SandboxCodeExecutor, reviewer: AssistantAgent | None, max_messages: int) -> AnalysisTeam:
    budget = SharedMessageBudget(max_messages)

    inner_stop = (ExecutorStatusTermination(executor, {"success"}, "Code executed successfully")
                  | ExecutorStatusTermination(executor, {"max_attempts"}, "Execution attempt limit reached")
                  | BudgetTermination(budget, owner=False))
    coding_team = RoundRobinGroupChat(
        [coder, executor_agent], name=CODING_TEAM_NAME,
        description="Coder writes the analysis script and the Executor runs it in the sandbox; "
                    "they repeat until the script runs successfully.",
        termination_condition=inner_stop,
    )

    external = ExternalTermination()
    outer_stop = (MaxMessageTermination(max_messages)
                  | BudgetTermination(budget, owner=True)
                  | ExecutorStatusTermination(executor, {"max_attempts"}, "Execution attempt limit reached")
                  | external)
    participants: list = [planner, coding_team]
    if reviewer is not None:
        participants.append(reviewer)
        outer_stop = TextMentionTermination(APPROVAL_TEXT, sources=[reviewer.name]) | outer_stop
    else:
        # Reviewer-less mode (used by the Phase-7 self-correction demo/tests): stop once code runs.
        outer_stop = ExecutorStatusTermination(executor, {"success"}, "Code executed successfully") | outer_stop

    team = RoundRobinGroupChat(participants, name="DataPilotTeam", termination_condition=outer_stop)
    return AnalysisTeam(team=team, coding_team=coding_team, budget=budget, external_stop=external,
                        reviewer=reviewer)
