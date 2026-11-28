"""Planner agent: question + dataset profile -> step-by-step analysis plan.

The agent itself is a standard AutoGen `AssistantAgent`; this module adds
parsing and validation of its output against the real dataset profile so
the workflow can detect invented columns, invented numbers or a need to ask
the user for clarification.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from autogen_agentchat.agents import AssistantAgent
from autogen_agentchat.messages import TextMessage
from autogen_core import CancellationToken
from autogen_core.models import ChatCompletionClient

from agents.prompting import build_task_message, bounded_context, load_prompt
from core.data_profiler import DatasetProfile

PLANNER_NAME = "Planner"
SECTIONS = ("ANALYSIS PLAN", "COLUMNS USED", "DATA QUALITY HANDLING", "CHARTS",
            "RESULTS TO REPORT", "CLARIFICATION NEEDED", "PLAN UPDATE")
_HEADING = re.compile(r"^\s*[#*\s]*(" + "|".join(SECTIONS) + r")\s*:?\s*[*]*\s*:?\s*$", re.I)
_BACKTICK = re.compile(r"`([^`]+)`")
_NUMBERED = re.compile(r"^\s*(\d+)[.)]\s+(.*\S)")
_BULLET = re.compile(r"^\s*[-*•]\s+(.*\S)")
# Looks like a *result* (money amount, percentage, thousands-separated figure).
_NUMERIC_CLAIM = re.compile(r"(\$\s?\d[\d,]*(\.\d+)?|\b\d+(\.\d+)?\s?%|\b\d{1,3}(,\d{3})+(\.\d+)?\b)")
_NONE = {"none", "none.", "n/a", "no", "-"}


def create_planner(model_client: ChatCompletionClient) -> AssistantAgent:
    return AssistantAgent(
        name=PLANNER_NAME,
        description="Designs a step-by-step data analysis plan from the question and dataset schema.",
        model_client=model_client,
        system_message=load_prompt("planner_prompt"),
        model_client_stream=False,
        model_context=bounded_context(),
    )


@dataclass
class ParsedPlan:
    raw: str
    sections: dict[str, list[str]] = field(default_factory=dict)

    def _items(self, name: str) -> list[str]:
        return self.sections.get(name, [])

    @property
    def is_update(self) -> bool:
        return "PLAN UPDATE" in self.sections and "ANALYSIS PLAN" not in self.sections

    @property
    def steps(self) -> list[str]:
        return self._items("ANALYSIS PLAN")

    @property
    def columns_used(self) -> list[str]:
        cols = []
        for line in self._items("COLUMNS USED"):
            cols += _BACKTICK.findall(line)
        return list(dict.fromkeys(cols))

    @property
    def charts(self) -> list[str]:
        return [m for line in self._items("CHARTS") for m in re.findall(r"[\w\-]+\.png", line)]

    @property
    def clarifications(self) -> list[str]:
        return [q for q in self._items("CLARIFICATION NEEDED") if q.strip().lower() not in _NONE]


def parse_plan(text: str) -> ParsedPlan:
    plan = ParsedPlan(raw=text)
    current: str | None = None
    for line in text.splitlines():
        m = _HEADING.match(line)
        if m:
            current = m.group(1).upper()
            plan.sections.setdefault(current, [])
            continue
        if current is None or not line.strip():
            continue
        item = _NUMBERED.match(line) or _BULLET.match(line)
        if item:
            plan.sections[current].append(item.groups()[-1].strip())
        elif plan.sections[current]:
            plan.sections[current][-1] += " " + line.strip()  # wrapped continuation line
        else:
            plan.sections[current].append(line.strip())
    return plan


def validate_plan(plan: ParsedPlan, profile: DatasetProfile) -> list[str]:
    """Return human-readable problems. Empty list = plan is consistent with the dataset."""
    problems: list[str] = []
    if plan.is_update:
        return problems
    if not plan.steps:
        problems.append("The plan has no numbered ANALYSIS PLAN steps.")
    real = {c.name for c in profile.columns}
    unknown = [c for c in plan.columns_used if c not in real]
    if unknown:
        problems.append("Plan references columns that do not exist in the dataset: "
                        + ", ".join(f"`{c}`" for c in unknown))
    if not plan.columns_used and plan.steps:
        problems.append("The plan does not list which dataset columns it uses.")
    claims = sorted({m.group(0) for step in plan.steps for m in _NUMERIC_CLAIM.finditer(step)})
    if claims:
        problems.append("Plan appears to state numerical results before any code ran: " + ", ".join(claims))
    return problems


async def run_planner(question: str, profile: DatasetProfile, model_client: ChatCompletionClient,
                      ) -> tuple[ParsedPlan, list[str]]:
    """Run the Planner alone (used for testing and the CLI; the team runs it in round-robin)."""
    planner = create_planner(model_client)
    task = build_task_message(question, profile)
    resp = await planner.on_messages([TextMessage(content=task, source="user")], CancellationToken())
    plan = parse_plan(resp.chat_message.to_text())
    return plan, validate_plan(plan, profile)


if __name__ == "__main__":  # python -m agents.planner "Why did revenue drop in September?"
    import asyncio
    import sys

    import pandas as pd

    from agents.llm import build_model_client
    from config import PROJECT_ROOT
    from core.data_profiler import profile_dataframe

    q = " ".join(sys.argv[1:]) or "Why did revenue decline in September compared to August?"
    csv = PROJECT_ROOT / "sample_data" / "sales_2026.csv"
    prof = profile_dataframe(pd.read_csv(csv), csv.name)

    async def _main() -> None:
        client = build_model_client()
        try:
            plan, problems = await run_planner(q, prof, client)
            print(plan.raw)
            print("\nVALIDATION:", problems or "OK")
        finally:
            await client.close()

    asyncio.run(_main())
