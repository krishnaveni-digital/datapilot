"""Phase 4+: agent construction, prompts, Planner parsing/validation.

Offline tests use AutoGen's ReplayChatCompletionClient (a scripted model that
runs through the real AssistantAgent code path). Tests marked `llm` call the
real OpenAI API and are skipped unless OPENAI_API_KEY is configured.
"""
import pandas as pd
import pytest
from autogen_agentchat.agents import AssistantAgent
from autogen_ext.models.replay import ReplayChatCompletionClient

from agents.llm import FALLBACK_MODEL_INFO, LLMConfigurationError, build_model_client
from agents.planner import create_planner, parse_plan, run_planner, validate_plan
from agents.prompting import build_task_message, load_prompt
from config import Settings, get_settings
from core.data_profiler import profile_dataframe

GOOD_PLAN = """**ANALYSIS PLAN:**
1. Load the CSV and drop exact duplicate rows.
2. Parse `order_date` with format '%Y-%m-%d' and derive a `month` column.
3. Compute revenue = `units` * `unit_price` * (1 - `discount`), treating missing discount as 0.
4. Aggregate revenue by month and `category`; compare August vs September 2026.
5. Rank the top 5 products contributing to the change.

### COLUMNS USED:
- `order_date` - monthly grouping
- `units`, `unit_price`, `discount` - revenue
- `category` - breakdown
- `product` - drivers

DATA QUALITY HANDLING:
- Drop 10 exact duplicate rows.
- Treat missing `discount` as 0 and report how many rows.

CHARTS:
- category_trend.png - grouped bar; x: category; y: revenue (USD); title: "Revenue by Category, Aug vs Sep 2026"
- product_contribution.png - horizontal bar; x: revenue change (USD); y: product; title: "Product contribution
  to revenue change"

RESULTS TO REPORT:
- revenue_by_category_month - revenue per category for Aug and Sep

CLARIFICATION NEEDED:
- none
"""


@pytest.fixture(scope="module")
def profile(request):
    from tests.conftest import SAMPLE_CSV
    return profile_dataframe(pd.read_csv(SAMPLE_CSV), "sales_2026.csv")


# ----------------------------------------------------------------------------- LLM provider
def test_model_client_requires_api_key(tmp_path):
    s = Settings(_env_file=None, output_dir=tmp_path, openai_api_key=None)
    with pytest.raises(LLMConfigurationError, match="OPENAI_API_KEY"):
        build_model_client(s)


def test_model_client_known_model(tmp_path):
    s = Settings(_env_file=None, output_dir=tmp_path, openai_api_key="sk-test-key-123456789012345",
                 openai_model="gpt-4.1-mini")
    client = build_model_client(s)
    assert client.model_info["family"] != FALLBACK_MODEL_INFO["family"]


def test_model_client_unknown_model_gets_fallback_info(tmp_path):
    s = Settings(_env_file=None, output_dir=tmp_path, openai_api_key="sk-test-key-123456789012345",
                 openai_model="some-future-model", openai_base_url="http://localhost:9999/v1")
    client = build_model_client(s)
    assert client.model_info == FALLBACK_MODEL_INFO


# ----------------------------------------------------------------------------- prompts
def test_prompts_load():
    p = load_prompt("planner_prompt")
    assert "NEVER state or guess numerical results" in p and "CLARIFICATION NEEDED" in p


def test_task_message_contents(profile):
    msg = build_task_message("Why did revenue drop?", profile,
                             previous_questions=[("Top region?", "East")])
    assert msg.startswith("USER QUESTION:\nWhy did revenue drop?")
    assert "/data/sales_2026.csv" in msg and "/output/results.json" in msg
    assert "REVENUE RULE" in msg and "Top region?" in msg
    # Host paths must never be exposed to the LLM.
    assert "C:\\" not in msg and "sessions" not in msg


# ----------------------------------------------------------------------------- parsing / validation
def test_parse_plan_sections_with_markdown_headings():
    plan = parse_plan(GOOD_PLAN)
    assert len(plan.steps) == 5 and plan.steps[0].startswith("Load the CSV")
    assert plan.columns_used == ["order_date", "units", "unit_price", "discount", "category", "product"]
    assert plan.charts == ["category_trend.png", "product_contribution.png"]
    assert plan.clarifications == []
    assert not plan.is_update


def test_valid_plan_passes_validation(profile):
    assert validate_plan(parse_plan(GOOD_PLAN), profile) == []


def test_unknown_column_detected(profile):
    bad = GOOD_PLAN.replace("- `category` - breakdown", "- `profit_margin` - breakdown")
    problems = validate_plan(parse_plan(bad), profile)
    assert any("`profit_margin`" in p for p in problems)


@pytest.mark.parametrize("claim", ["$143,588", "fell by 32.4%", "dropped 68,846 dollars"])
def test_invented_numbers_flagged(profile, claim):
    bad = GOOD_PLAN.replace("compare August vs September 2026.", f"revenue {claim} in September.")
    problems = validate_plan(parse_plan(bad), profile)
    assert any("numerical results" in p for p in problems)


def test_clarification_extracted(profile):
    text = GOOD_PLAN.replace("CLARIFICATION NEEDED:\n- none",
                             "CLARIFICATION NEEDED:\n- The dataset has no cost column; how should profit be computed?")
    assert parse_plan(text).clarifications == ["The dataset has no cost column; how should profit be computed?"]


def test_plan_update_is_recognised(profile):
    plan = parse_plan("PLAN UPDATE:\n- Use `unit_price`, not `price`.\n- Keep everything else.")
    assert plan.is_update and validate_plan(plan, profile) == []


def test_empty_plan_rejected(profile):
    assert validate_plan(parse_plan("I think we should look at the data."), profile)


# ----------------------------------------------------------------------------- agent (offline)
async def test_planner_agent_roundtrip_offline(profile):
    client = ReplayChatCompletionClient([GOOD_PLAN])
    agent = create_planner(client)
    assert isinstance(agent, AssistantAgent) and agent.name == "Planner"
    plan, problems = await run_planner("Why did revenue decline in September?", profile, client)
    assert problems == [] and len(plan.steps) == 5


# ----------------------------------------------------------------------------- agent (live LLM)
def _live_client():
    get_settings.cache_clear()
    s = get_settings()
    if s.openai_api_key is None:
        pytest.skip("OPENAI_API_KEY not configured")
    return build_model_client(s)


@pytest.mark.llm
async def test_planner_live_sales_question(profile):
    client = _live_client()
    try:
        plan, problems = await run_planner(
            "Why did revenue decline in September compared to August?", profile, client)
    finally:
        await client.close()
    print(plan.raw)
    assert problems == [], problems
    assert len(plan.steps) >= 3
    assert {"units", "unit_price", "discount", "order_date"} <= set(plan.columns_used)
    assert plan.charts and plan.clarifications == []


@pytest.mark.llm
async def test_planner_live_asks_for_clarification_on_missing_columns(profile):
    client = _live_client()
    try:
        plan, _ = await run_planner(
            "What is our profit margin by supplier, after shipping costs?", profile, client)
    finally:
        await client.close()
    print(plan.raw)
    assert plan.clarifications, "Planner should ask for clarification: no cost/supplier/shipping columns exist"


# ============================================================================= Coder (Phase 5)
from pathlib import Path  # noqa: E402

from agents.coder import create_coder, extract_code, extract_fix_note  # noqa: E402
from core.code_validator import validate_code  # noqa: E402

REFERENCE_CODE = (Path(__file__).parent / "fixtures" / "reference_analysis.py").read_text(encoding="utf-8")


def test_extract_code_prefers_python_block():
    text = ("FIX: wrong column\n```json\n{\"a\": 1}\n```\nsome text\n```python\nprint('py')\n```\n"
            "```sh\nrm -rf /\n```")
    assert extract_code(text) == "print('py')"


def test_extract_code_untagged_and_last_block():
    assert extract_code("```\nprint(1)\n```\n```\nprint(2)\n```") == "print(2)"
    assert extract_code("```python\nx = 1\n```\nthen\n```python\nx = 2\n```") == "x = 2"


def test_extract_code_ignores_other_languages_and_prose():
    assert extract_code("```json\n{}\n```\nno python here ```") is None
    assert extract_code("just prose") is None
    assert extract_code("```python\n   \n```") is None
    assert extract_code("```python\nunclosed = True") is None


def test_extract_fix_note():
    assert extract_fix_note("**FIX:** column is `unit_price` not `price`\n```python\n```") == \
        "column is `unit_price` not `price`"
    assert extract_fix_note("```python\nx=1\n```") is None


def test_coder_prompt_contract():
    p = load_prompt("coder_prompt")
    for must in ("ONE ```python code block", "/output/results.json", "FIX: <root cause",
                 "matplotlib.use(\"Agg\")", "Copy-on-write", "Never hard-code numbers"):
        assert must in p, must


async def test_coder_agent_offline_roundtrip(profile):
    from autogen_agentchat.messages import TextMessage
    from autogen_core import CancellationToken
    reply = f"Implements the plan.\n```python\n{REFERENCE_CODE}\n```"
    coder = create_coder(ReplayChatCompletionClient([reply]))
    assert coder.name == "Coder"
    resp = await coder.on_messages([TextMessage(content=GOOD_PLAN, source="Planner")], CancellationToken())
    code = extract_code(resp.chat_message.to_text())
    assert code is not None and validate_code(code).ok


@pytest.mark.llm
async def test_coder_live_plan_to_valid_code(profile):
    """Real chain: Planner -> Coder. Code must parse, pass validation and use the real data path."""
    from autogen_agentchat.messages import TextMessage
    from autogen_core import CancellationToken
    client = _live_client()
    try:
        question = "Why did revenue decline in September compared to August?"
        task = build_task_message(question, profile)
        planner, coder = create_planner(client), create_coder(client)
        task_msg = TextMessage(content=task, source="user")
        plan_resp = await planner.on_messages([task_msg], CancellationToken())
        code_resp = await coder.on_messages([task_msg, plan_resp.chat_message], CancellationToken())
    finally:
        await client.close()
    text = code_resp.chat_message.to_text()
    code = extract_code(text)
    print(text)
    assert code, "Coder returned no python block"
    result = validate_code(code)
    assert result.ok, result.errors
    assert "/data/sales_2026.csv" in code and "results.json" in code
    assert "savefig" in code and "set_ylabel" in code


@pytest.mark.llm
async def test_coder_live_repairs_reported_error(profile):
    """Coder receives a real traceback for a buggy script and must return a fixed full script."""
    from autogen_agentchat.messages import TextMessage
    from autogen_core import CancellationToken
    buggy = REFERENCE_CODE.replace('df["unit_price"]', 'df["price"]')
    traceback_text = (
        "Execution failed (exit code 1):\nTraceback (most recent call last):\n"
        '  File "/workspace/analysis.py", line 26, in <module>\n'
        '    df["revenue"] = df["units"] * df["price"] * (1 - df["discount"])\n'
        "KeyError: 'price'"
    )
    client = _live_client()
    try:
        coder = create_coder(client)
        msgs = [TextMessage(content=build_task_message("Why did revenue decline in September?", profile),
                            source="user"),
                TextMessage(content=GOOD_PLAN, source="Planner"),
                TextMessage(content=f"```python\n{buggy}\n```", source="Coder"),
                TextMessage(content=traceback_text, source="Executor")]
        resp = await coder.on_messages(msgs, CancellationToken())
    finally:
        await client.close()
    text = resp.chat_message.to_text()
    print(text)
    code = extract_code(text)
    assert extract_fix_note(text), "Coder must start with 'FIX: <root cause>'"
    assert code and validate_code(code).ok
    assert 'df["price"]' not in code and "unit_price" in code


def test_blank_base_url_env_does_not_break_client(tmp_path, monkeypatch):
    """Compose env_file injects OPENAI_BASE_URL='' into the process; the client must still use api.openai.com."""
    monkeypatch.setenv("OPENAI_BASE_URL", "")
    s = Settings(_env_file=None, output_dir=tmp_path, openai_api_key="sk-test-key-123456789012345")
    client = build_model_client(s)
    assert str(client._client.base_url).startswith("https://api.openai.com/v1")


def test_short_error_hides_tracebacks():
    from core.agent_workflow import _short_error
    exc = RuntimeError("APIConnectionError: Connection error.\nTraceback:\nTraceback (most recent call last):\n  File x")
    msg = _short_error(exc)
    assert "Traceback" not in msg and msg.startswith("RuntimeError: APIConnectionError: Connection error.")
    assert "could not reach the LLM provider" in msg
