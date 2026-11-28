# DataPilot – Self-Correcting Data Analyst

A multi-agent AI data analyst. Upload a sales CSV and ask a business question in plain English. Five
Microsoft AutoGen agents plan the analysis, write pandas/matplotlib code, run it in an isolated Docker
sandbox, fix their own errors and review the result. You approve the result before it is final.

> **Status:** all 14 phases are complete. **316 offline and Docker tests** pass, plus live LLM tests. The
> Docker Compose stack passes **19/19 deployment checks**, including a full live analysis, and was tested
> behind Nginx with HTTPS in a real browser.
>
> - **Deploy:** [docs/DEPLOYMENT_HOSTINGER.md](docs/DEPLOYMENT_HOSTINGER.md)
> - **Security:** [docs/SECURITY.md](docs/SECURITY.md)
> - **Test matrix:** [docs/TEST_MATRIX.md](docs/TEST_MATRIX.md)

---

## Architecture

```
 Browser ──HTTPS──► Nginx ──► [app] Streamlit + AutoGen agents       (has OPENAI_API_KEY, NO docker socket)
                                   │  HTTP + bearer token, internal network only
                                   ▼
                              [sandbox-runner] small FastAPI service  (has docker socket, NO API keys,
                                   │                                    not reachable from the internet)
                                   ▼  docker run (ephemeral, per execution)
                              [sandbox] python:3.12-slim + pandas/numpy/matplotlib
                                  --network none, non-root, read-only rootfs, cap-drop ALL,
                                  no-new-privileges, CPU/mem/pids limits, timeout,
                                  mounts: /data (CSV, read-only)  /output (charts, results)
```

### Agents (AutoGen AgentChat 0.7.x)

| Agent | AutoGen class | Responsibility |
|---|---|---|
| **Planner** | `AssistantAgent` | Reads the question and the dataset profile, then writes a step-by-step plan. Flags data-quality issues. Never invents numbers. |
| **Coder** | `AssistantAgent` | Turns the plan into one complete `analysis.py`. When it gets back an execution error or Reviewer feedback, it fixes the root cause. |
| **Executor** | `CodeExecutorAgent` + custom `SandboxCodeExecutor` | Runs the Coder's code block in the Docker sandbox. Returns stdout, stderr and the exit code, and collects charts and the results JSON. Enforces `MAX_EXECUTION_ATTEMPTS`. |
| **Reviewer** | `AssistantAgent` | Checks the real output against the question: columns, plausibility, NaNs, chart titles, axis labels and units. Replies `APPROVED` or `FEEDBACK: …`. |
| **UserProxy** | `UserProxyAgent` (async `input_func`) | Stands in for the human. Its input comes from Streamlit approve/request-changes/follow-up controls, never from terminal `input()`. |

**Team:** `RoundRobinGroupChat([Planner, Coder, Executor, Reviewer])`, terminated by
`TextMentionTermination("APPROVED", sources=["Reviewer"]) | MaxMessageTermination(MAX_AGENT_MESSAGES)`.
Team state is saved with `save_state()` and restored with `load_state()`. That way a follow-up
question or a change request continues the same conversation without re-uploading the dataset.

---

## Project layout

```
app.py                Streamlit UI (Phase 3)
config.py             Typed settings from env/.env
agents/               One module per agent + team.py (orchestration)
core/                 data loading/profiling, workflow, code validation, sessions, outputs
prompts/              Agent system prompts (plain text, editable without code changes)
sandbox/              Sandbox image + runner service
utils/                logging (secret redaction), security, helpers
sample_data/          sales_2026.csv + deterministic generator
outputs/              Per-session charts / reports / scripts (git-ignored)
tests/                pytest suite
docs/                 Deployment guide (Phase 14)
```

---

## Local development (Windows / macOS / Linux)

Requirements: Python 3.12, Docker Desktop (or Docker Engine), Git.

```bash
# 1. Create the virtual environment (uv shown; plain `python3.12 -m venv .venv` also works)
pip install uv
uv python install 3.12
uv venv .venv --python 3.12
uv pip install --python .venv -r requirements-dev.txt

# 2. Configure
cp .env.example .env        # then set OPENAI_API_KEY
```

### Run the app

```bash
.venv/Scripts/python -m streamlit run app.py      # Windows  -> http://localhost:8501
.venv/bin/python -m streamlit run app.py          # macOS / Linux
```

In the sidebar, click **Use sample sales dataset** to try it without uploading a file.

### Tests

```bash
.venv/Scripts/python -m pytest          # Windows
.venv/bin/python -m pytest              # macOS / Linux
```

**Running the tests in Docker (recommended on Windows).** Windows 11 *Smart App Control* can block unsigned Python extension modules, for example pandas' `interval.pyd` (`WinError 4551`). The same tests then run in a Linux container that matches the VPS:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\run_tests_in_docker.ps1            # offline + docker tests
powershell -ExecutionPolicy Bypass -File scripts\run_tests_in_docker.ps1 -m llm -s  # live LLM tests (paid)
```

- `scripts/run_tests_in_docker.sh` does the same on macOS and Linux.
- The script builds the `test` target of the root `Dockerfile` and bind-mounts the source (edits apply without rebuilding).
- For **this local test container only**, it mounts the Docker socket so sandbox tests can start sandbox containers. The production app container never gets the socket.

Markers: `-m docker` runs tests that need the Docker daemon and the sandbox image. `-m llm` runs
tests that make real (paid) OpenAI calls.

---

## Configuration

All settings live in `.env` (see `.env.example`). The main ones:

| Variable | Default | Meaning |
|---|---|---|
| `OPENAI_API_KEY` | – | Required. Only the app container reads it. |
| `OPENAI_MODEL` | `gpt-4.1-mini` | Any OpenAI (or OpenAI-compatible) chat model |
| `MAX_AGENT_MESSAGES` | `12` | Hard stop for one agent run |
| `MAX_EXECUTION_ATTEMPTS` | `4` | Sandbox runs allowed per run |
| `EXECUTION_TIMEOUT` | `60` | Seconds per sandbox execution |
| `MAX_UPLOAD_SIZE_MB` | `25` | Upload limit |
| `SANDBOX_MODE` | `local` | `local` = direct Docker (dev); `remote` = sandbox-runner service |
| `APP_PASSWORD` | – | Login screen for the whole app. **Set it before exposing the app on the internet** |
| `MAX_QUESTIONS_PER_HOUR` | `30` | Questions per browser session per hour (protects your OpenAI budget) |
| `MAX_CONCURRENT_ANALYSES` | `3` | Analyses running at once across all users |
| `HUMAN_APPROVAL_TIMEOUT_S` | `7200` | An unanswered approval is cancelled after this many seconds |
| `SANDBOX_MAX_OUTPUT_MB` | `100` | Total size cap for one execution's `/output` (runner service) |

## Running with Docker Compose (production stack)

```bash
cp .env.example .env              # set SANDBOX_RUNNER_TOKEN (and APP_PASSWORD before going public)
# put your OpenAI key in secrets/openai_api_key.txt (one line)
docker compose up -d --build      # builds the app, runner and sandbox images, then starts the stack
docker compose ps                 # app and sandbox-runner should be "healthy"
bash scripts/verify_deployment.sh # 18 health/isolation/security checks + a real sandbox job
bash scripts/verify_deployment.sh --llm   # also one full live analysis (about 1-2 cents)
```

Open **http://127.0.0.1:8501**. Phase 14 puts Nginx with HTTPS in front of it on the VPS.

| Service | Role | Hardening |
|---|---|---|
| `app` | Streamlit and the agents | uid 10000, **read-only** root filesystem, `cap_drop: ALL`, `no-new-privileges`, **no Docker socket**, port bound to `127.0.0.1` only, OpenAI key as a **Docker secret**, 2 CPU / 2 GB |
| `sandbox-runner` | starts the sandbox containers | the only service with `docker.sock`; **no API key**, no published port, `internal` network with **no internet**, read-only, `cap_drop: ALL`, token auth, 0.5 CPU / 256 MB |
| `sandbox-image` | one-shot build of `datapilot-sandbox:latest` | `network_mode: none` |
| `init-data` | one-shot: creates the data folder and gives it to uid 10000 | `network_mode: none` |

**Networks:**

- `frontend` gives the app internet access for the OpenAI API.
- `backend` is `internal: true`: the app and runner can reach each other, but nothing on it can reach the internet.

Sandbox containers run with `--network none`.

**Shared data:** `${DATAPILOT_DATA_DIR}` (default `/srv/datapilot/outputs`) is mounted at the **same path** in the app and the runner. When the runner asks the Docker engine to bind-mount a job folder into a sandbox, that path is valid on the host. Data survives `docker compose down` and `up`.

**Production settings:** logs rotate (10 MB × 3), every service has `restart: unless-stopped` and a health check, and Streamlit's file watcher is off.

## Deploying to a Hostinger VPS

**[docs/DEPLOYMENT_HOSTINGER.md](docs/DEPLOYMENT_HOSTINGER.md)** walks through it step by step, using placeholders for your IP, domain and credentials:

- SSH and a non-root user;
- installing Docker, Nginx, Certbot and the firewall (`deploy/scripts/server_setup.sh`);
- cloning from GitHub, `.env` and the key file;
- building and starting the stack, then verifying it (`scripts/verify_deployment.sh`);
- Nginx with Let's Encrypt HTTPS (`deploy/nginx/`);
- logs, restarts and updates (`deploy/scripts/update.sh`);
- optional gVisor sandbox isolation (`SANDBOX_RUNTIME=runsc`);
- backups, troubleshooting, and a go-live security checklist.

**How the Nginx config was tested.** It was run locally with Nginx 1.24 (Ubuntu 24.04's version) in front of the Compose stack, with these results:

- HTTP→HTTPS redirect;
- the WebSocket upgrade works, and a foreign `Origin` is rejected;
- all security headers are present;
- uploads over 30 MB get 413;
- a headless Chromium loaded the app and used it with **no CSP violations, console errors or failed requests**.

## Security

See **[docs/SECURITY.md](docs/SECURITY.md)** for the threat model, the controls and the residual risks. In summary:

- **Generated code** is checked by static validation, then run in a fresh, network-less, read-only, non-root container with resource, time and output-size limits.
- **Your API key** never reaches the sandbox, logs, the UI, output files or Docker images, and that's tested.
- **Dataset content** is treated as untrusted (prompt-injection hardening), and LLM-written markdown is sanitised so it can't exfiltrate data through remote images or links.
- **Approval** requires the Reviewer, deterministic checks, numbers traced to the output, and finally you.
- **Access and cost:** an optional login (`APP_PASSWORD`) and a per-session rate limit.

`pip-audit` reports no known vulnerabilities in the pinned dependencies.

Every requirement in the project brief is mapped to its tests in **[docs/TEST_MATRIX.md](docs/TEST_MATRIX.md)**.

---

## Development phases

| # | Phase | Status |
|---|---|---|
| 1 | Environment & project structure | ✅ done |
| 2 | CSV upload & data profiling | ✅ done |
| 3 | Streamlit interface | ✅ done |
| 4 | Planner agent | ✅ done (live tests pass) |
| 5 | Coder agent + static code validation | ✅ done (live tests pass) |
| 6 | Docker executor / sandbox | ✅ done |
| 7 | Automatic error correction | ✅ done (live demo passes) |
| 8 | Reviewer agent | ✅ done (live tests pass) |
| 9 | UserProxy & human approval | ✅ done (live tests pass) |
| 10 | Multi-agent orchestration (Streamlit ↔ agents) | ✅ done (live app test passes) |
| 11 | Charts & PDF report | ✅ done (live test passes) |
| 12 | Testing & security validation | ✅ done ([test matrix](docs/TEST_MATRIX.md), [security notes](docs/SECURITY.md)) |
| 13 | Docker Compose | ✅ done (19/19 deployment checks incl. live analysis) |
| 14 | Hostinger VPS deployment guide | ✅ done ([guide](docs/DEPLOYMENT_HOSTINGER.md), Nginx tested with a real browser) |

## Data ingestion & profiling

**`core/data_loader.py`: `load_csv(bytes, filename)`**

It works on the uploaded bytes and never opens a path the user supplies.

- **Rejects:**
  - files that aren't `.csv`/`.txt`;
  - files over the size or row limit;
  - binary files, such as an `.xlsx` renamed to `.csv`;
  - files that are empty or have headers but no rows;
  - malformed rows;
  - duplicate or missing header names;
  - more than 500 columns.
- **Handles:** UTF-8, UTF-8 with BOM, cp1252 and latin-1 encodings, and `, ; \t |` delimiters.
- **On failure:** raises `DatasetValidationError` with a message written for a non-technical user.

**`core/data_profiler.py`: `profile_dataframe(df)`**

It inspects whatever was uploaded and doesn't assume a fixed schema.

- **Column roles:** each column is classed as datetime, numeric, numbers stored as text, boolean, categorical, identifier or text.
- **Dates:** the date format is detected from a list of explicit formats. If both day/month and month/day order fit every value, the column is flagged as **ambiguous** instead of being guessed.
- **Quality report:** missing values, duplicate rows, constant columns, negative quantities, and numbers stored as text.
- **Sales mapping:** columns are matched to sales fields by synonym, so `Qty` maps to units and `Price` to unit price.
- **Discount format:** detected as `fraction`, `percent` or a `"10%"`-style string. When it's ambiguous or invalid, revenue is **blocked** and a clarifying question is raised instead.
- **`compute_revenue()`:** a reference revenue calculation, used to check the agents' numbers.
- **`to_prompt_text()`:** a schema summary under 4 kB, computed once per dataset and reused by every agent call to keep costs down.

**Performance:** a 17 MB file with 300k rows takes about 0.1 s to load and 1.0 s to profile.

## Agents

### LLM provider (`agents/llm.py`)
`build_model_client(settings)` is the only place a model client is created, and it looks up the provider in a registry (`PROVIDERS`). `openai` is registered now, including OpenAI-compatible endpoints through `OPENAI_BASE_URL`.

- Model names that AutoGen doesn't recognise get a conservative fallback `model_info` instead of crashing.
- Calls use `temperature=0.1` by default, `seed=42`, a 120 s timeout and 2 retries.

### Shared task message (`agents/prompting.py`)
Every run opens with one message, built once and reused by every agent. It contains:

- the user's question;
- the dataset profile (`to_prompt_text()`);
- the sandbox paths: `/data/<file>` (read-only), `/output/charts/`, `/output/results.json`;
- short Q&A from earlier in the session, for follow-up questions.

Host paths are never sent to the LLM.

### Planner (`agents/planner.py`, `prompts/planner_prompt.txt`)
An AutoGen `AssistantAgent`.

- **Output format:** `ANALYSIS PLAN`, `COLUMNS USED`, `DATA QUALITY HANDLING`, `CHARTS`, `RESULTS TO REPORT` and `CLARIFICATION NEEDED`. On later turns it replies with a short `PLAN UPDATE` instead of repeating the whole plan, which keeps tokens down.
- **`validate_plan()` checks** the output against the real profile:
  - columns that don't exist in the dataset;
  - numbers stated before any code ran (`$…`, `…%`, `12,345`);
  - plans with no steps.
- **Clarifications:** the `CLARIFICATION NEEDED` items are extracted so the workflow can ask the user.

### Coder (`agents/coder.py`, `prompts/coder_prompt.txt`)
An AutoGen `AssistantAgent` that returns **one complete script** in a ```python block.

- **Paths:** it reads `/data/<file>` and writes `/output/charts/*.png` and `/output/results.json`. The results file has the keys `question`, `metrics`, `tables`, `data_quality` and `charts`.
- **Determinism rules:** no randomness, explicit sorting, rounding only at the end, and no dependence on today's date.
- **Chart rules:** title, axis labels with units, thousands separators and `savefig` (never `plt.show`).
- **pandas 3 pitfalls** are spelled out: the `str` dtype, copy-on-write, and `ME`/`QE` frequency aliases.
- **Fixes:** given an error or Reviewer feedback, it starts with `FIX: <root cause>` and returns the **full** corrected script.

`extract_code()` reads markdown fences line by line and takes the last block tagged `python`. Blocks tagged `json` or `sh` are ignored, as are unclosed fences.

### Static code validation (`core/code_validator.py`)
It parses the code with `ast` and never executes or imports it. The Docker sandbox (Phase 6) is the security boundary; this is a second layer that also gives the Coder fast, specific feedback. It **rejects**:

- imports outside an allowlist (pandas, numpy, matplotlib and a basic subset of the standard library);
- `eval`, `exec`, `compile`, `__import__`, `input` and similar calls;
- `os.system`/`popen`/`environ`/`getenv`/`remove`…;
- dunder escapes such as `().__class__.__subclasses__()`, and dynamic `getattr`;
- network and file URLs;
- pandas readers that use the network, clipboard or pickles;
- absolute paths outside `/data` and `/output`, and `..` path segments;
- syntax errors, reported with their line number;
- scripts over 60 KB;
- scripts that don't write `/output/results.json`.

When validation fails, the problems are sent back to the Coder as `CODE VALIDATION FAILED - the script was NOT executed…`, so it can fix them like any other error.

### Executor and Docker sandbox (`agents/executor.py`, `core/sandbox.py`, `sandbox/`)

The **Executor** is AutoGen's stock `CodeExecutorAgent` with `sources=["Coder"]` and `supported_languages=["python"]`. It is driven by a custom `SandboxCodeExecutor`, which implements AutoGen's `CodeExecutor` interface. For each Coder message, the executor:

1. takes the **last** ```python block;
2. enforces `MAX_EXECUTION_ATTEMPTS`;
3. runs the static validation (invalid code never reaches Docker);
4. runs the script in a **fresh container**;
5. checks the output contract (a valid `results.json`).

It then reports the result to the team:

- **Success:** `EXECUTION SUCCEEDED`, followed by stdout, `results.json` and the list of charts. The Reviewer sees the real numbers.
- **Failure:** `EXECUTION FAILED` followed by the full traceback, `EXECUTION TIMED OUT`, or `MAX_EXECUTION_ATTEMPTS_REACHED`.

**Container hardening:** every run uses these `docker run` settings, verified by `tests/test_security.py`:

| Control | Setting |
|---|---|
| Network | `--network none` (no TCP, no DNS) |
| Filesystem | `--read-only` rootfs; `/data` and `/workspace` are read-only; only `/output` (per-attempt dir) and a 64 MB `noexec` `/tmp` are writable |
| Identity | uid/gid `10001`, `--cap-drop ALL` (CapEff = 0), `no-new-privileges` |
| Resources | `--memory` = `--memory-swap` (no swap), `--cpus`, `--pids-limit 128`, per-process rlimits (file size, open files, CPU) |
| Time | wall-clock `EXECUTION_TIMEOUT`, then kill |
| Secrets | **no host environment is passed in**. The container sees only an exact allowlist of image variables |
| Cleanup | the container is always removed, including after a timeout or crash |
| Output | collected without following symlinks or reparse points; only `results.json` (≤ 2 MB) and up to 12 PNG charts (checked by file signature, ≤ 10 MB each) are accepted |

The sandbox image (`sandbox/Dockerfile`) is based on `python:3.12-slim`. It has the **same pandas, numpy, matplotlib and pyarrow versions as the app**, pip removed, and `PYTHONHASHSEED=0` so output order is reproducible. Build it with:

```bash
docker build -t datapilot-sandbox:latest sandbox/
```

**Two sandbox modes:**

- `SANDBOX_MODE=local` (development): the app talks to Docker directly.
- `SANDBOX_MODE=remote` (Compose/VPS): the app calls `sandbox/runner_service.py`. This small FastAPI service is the **only** component with Docker socket access. It is never published to the internet, requires a bearer token (compared in constant time), takes its limits from its own environment (clients can't raise them), only accepts job paths under `SANDBOX_ROOT`, caps concurrent runs, and never receives the OpenAI key.

> ⚠️ Access to the Docker socket is effectively root on the host. That's why only the runner has it, the
> runner only ever starts the fixed sandbox image with the flags above, and it can only be reached
> through the internal Compose network.

### Self-correction loop and orchestration (`agents/team.py`, `agents/termination.py`, `core/agent_workflow.py`)

```
outer  RoundRobinGroupChat [ Planner , CodingTeam , Reviewer ]
inner  CodingTeam = RoundRobinGroupChat [ Coder , Executor ]   ← repeats until the code runs
```

A flat round-robin would route every failed run through the Reviewer and the Planner before the Coder could fix it. Nesting a Coder↔Executor team instead gives a tight fix-and-rerun loop. The inner team ends when the Executor's **authoritative** status, read from `SandboxCodeExecutor.last_status` and not from message text, is `success` or `max_attempts`, or when the message budget runs out.

**Termination:**

- `TextMentionTermination("APPROVED", sources=["Reviewer"])`;
- `MaxMessageTermination(MAX_AGENT_MESSAGES)`;
- a **`SharedMessageBudget`**, attached to *both* teams and deduplicated by message ID. AutoGen only checks the outer condition after the inner team finishes its turn, so without this the inner loop could overshoot the 12-message cap. There is a test for this;
- the attempt limit;
- `ExternalTermination`, used when the Planner asks for clarification.

The count includes the user's question.

`AnalysisWorkflow.execute()` streams the team's messages and records what actually happens into the `AnalysisRun`: the plan and its updates, every code version, every execution (from the executor callback), and the Coder's `FIX:` notes. It also tracks messages used and token usage. When the run ends it saves the last *working* script as `runs/<id>/scripts/analysis.py`, together with its charts and `results.json`. A run is never marked approved without the Reviewer.

### Reviewer (`agents/reviewer.py`, `prompts/reviewer_prompt.txt`, `core/review_checks.py`)

The Reviewer is the quality gate, and **successful execution is not a reason to approve**. It receives the question, the profile, the plan, the code and the Executor's report. That report includes three pieces of real evidence:

- **`CHART METADATA`:** each chart's title and axis labels, captured from the actual rendered matplotlib figures by a `sitecustomize.py` hook in the sandbox image, because the Reviewer can't see images.
- **`AUTOMATED CHECKS`:** deterministic `PASS`/`WARN`/`FAIL` results:
  - metrics present;
  - no NaN, infinite or null values;
  - every chart listed in `results.json` was actually produced;
  - every chart has a title and x/y labels;
  - units on the axes;
  - data-quality handling reported;
  - every column the **revenue rule** requires is read.
- **`RESULTS.JSON` and stdout:** the real numbers.

**Reply format:** the Reviewer writes `REVIEW NOTES` (8 PASS/FAIL items; item 2 must **quote the line of code that computes revenue** and compare it with the revenue rule), then `VERDICT: APPROVED` or `VERDICT: FEEDBACK`:

- **FEEDBACK** includes bullets for the Coder and goes back through the Planner's `PLAN UPDATE` to the CodingTeam.
- **APPROVED** includes a `FINAL ANSWER` JSON: direct answer, key findings, metrics, methodology and suggested questions.

**Guards in the workflow:**

- An approval only counts if the parsed verdict is `APPROVED` (`NOT APPROVED` is a rejection), the latest execution succeeded, and no automated check is `FAIL`.
- **Answer grounding:** every number in the final answer must match a number in the output, at the answer's own precision. Two forms are also accepted: an exact, to-the-cent difference of two output values, and scaled forms like `$420.6k`. Anything else, such as `$339,700.00` for `339,699.53`, is flagged to the user in the UI.
- An approved run ends in `awaiting_approval`, for the human to decide in Phase 9.

### UserProxy, human approval and follow-ups (`agents/user_proxy.py`, `prompts/user_proxy_prompt.txt`)

One **`AnalysisEngine`** per browser session owns **one AutoGen team** and reuses it for every question in that session.

```
ask(run) → team round → Reviewer APPROVED → UserProxyAgent asks the human (HumanGate)
             APPROVE → status "approved"
             CHANGES → same team resumes with a UserProxy "HUMAN CHANGE REQUEST" message
                       → Planner PLAN UPDATE → Coder → Executor → Reviewer → ask the human again (max 3 rounds)
follow-up → ask(new run) on the same team: same dataset and conversation, turn order reset to the Planner
```

**Human input:**

- The human is represented by AutoGen's real **`UserProxyAgent`**. Its `input_func` awaits a thread-safe **`HumanGate`**, which the Streamlit buttons resolve. Terminal `input()` is never used.
- The human's decision enters the team conversation as a genuine `TextMessage` from `UserProxy`.
- Free text is treated as a change request, **never** as an approval.

**Approval rules:**

- The gate only opens after the Reviewer has approved *in the current round*. A revision that isn't re-approved is reported as **NOT approved**, even if an earlier version was approved.
- If the Reviewer approves without writing the `FINAL ANSWER` JSON, the engine asks it once, directly, for just that JSON.
- If it leaves the headline `metrics` empty, they are filled with exact values from `results.json`.

**Follow-ups:**

- Before each follow-up, `reset_turn_order()` resets the RoundRobin managers, including the nested CodingTeam's, through `save_state`/`load_state`. So a follow-up always starts with the Planner, even if the previous question stopped mid-loop.
- Each question gets its own `runs/<id>/` folder, and the dataset is never uploaded again.

**Cost control:**

- Each LLM agent uses `HeadAndTailChatCompletionContext(head_size=1, tail_size=12)`. It always keeps the first task message (question, dataset profile and sandbox contract) plus the latest messages, so a long session's prompt stops growing.
- A follow-up costs about 35–40k input tokens with `gpt-4.1-mini`, around 1.5¢.

### Streamlit ↔ agents (`core/engine_runner.py`, `app.py`)

Streamlit re-runs the whole script on every click, so the agents can't run inside a script run. Instead, each browser session gets an **`EngineRunner`**: a background thread with its own asyncio event loop, which owns the session's `AnalysisEngine` (one AutoGen team) and its `HumanGate`.

- **Submitting:** clicking **Analyze** calls `runner.submit(run)` and returns immediately. The agents update the `AnalysisRun` in place.
- **Live progress:** the run panel is an `st.fragment(run_every=1.5s)`, so the workflow stepper, agent activity, code, executions and reviews update live without re-running the page. Auto-refresh **stops while you're asked to decide**, so typing feedback is never disturbed. Each phase change (working → waiting for you → finished) triggers one full rerun, which re-enables the inputs.
- **Decisions:** **Approve**, **Request changes** and **Discard** resolve the `HumanGate`, which reaches the `UserProxyAgent` inside the running team. The UI never sets a run's status itself, and the controls only appear while the gate is actually waiting on a Reviewer-approved run.
- **Follow-ups:** they go to the same runner and team. After every question the team conversation is saved to the session (`team_state`, plus `team_state.json`). If the runner has to be rebuilt, it resumes from that saved state.

**Limits and cleanup:**

- `MAX_CONCURRENT_ANALYSES` (default 3) caps concurrent analyses across all users. Extra jobs show "Waiting for a free analysis slot".
- `HUMAN_APPROVAL_TIMEOUT_S` (default 2 h) cancels a review nobody answers, so no thread waits forever.
- **Reset session** stops the runner thread before deleting files. Loading a new dataset gives you a fresh runner and team, because a team is bound to one dataset. While an analysis runs, the dataset can't be changed.
- **Demo options** in the sidebar has a toggle for the deliberate-bug demo on the next question.

**Downloads:**

- `analysis.py` is the last script that **executed successfully** (not merely the latest draft).
- `results.json`, the charts and the full agent log are also available.
- Charts are fully decoded with Pillow before they are accepted, so a corrupt image can't break the page.

### Charts, report and outputs (`sandbox/datapilot.mplstyle`, `core/output_manager.py`, `core/report_generator.py`)

**House chart style.** It's applied automatically inside the sandbox through `sitecustomize.py`, and it's visual only; numbers never change.

- The validated colour-blind-safe categorical palette, in its fixed order.
- Text in text colours, a recessive hairline grid on the value axis, no top or right spines, 2 px lines, left-aligned bold titles, and `bbox="tight"` so labels never clip.

**Coder chart rules:**

- No hard-coded category colours; blue/red only for increases and decreases.
- **One value axis**: `twinx` is an automated FAIL.
- A legend for two or more series.
- Value labels with `fmt="{:,.0f}"`. A label that prints a format pattern instead of numbers, such as a literal `%,.0f`, is caught from the real rendered figure and is an automated FAIL.

**Standard sales charts.** For revenue questions the Planner requests `category_trend.png`, `region_breakdown.png`, `monthly_trend.png` and `product_contribution.png`, adapted to the question.

**Files for each question** (`outputs/sessions/<session>/runs/<run_id>/`):

| File | Contents |
|---|---|
| `scripts/analysis.py` | the last script that **executed successfully** |
| `charts/*.png` | the charts, each validated by fully decoding it |
| `results.json` | machine-readable results |
| `metadata.json`, `agent_log.json` | the full run record and agent conversation, with dataset and script SHA-256 hashes |
| `reports/final_report.pdf` | generated **after you approve** |
| `attempt_<n>/` | every raw sandbox attempt, kept for audit |

The UI offers each file, plus **All outputs (.zip)**.

**Reproducibility check.** After approval, `analysis.py` is re-run in a **fresh** sandbox container with the same dataset. The engine compares `results.json` and stdout with the approved run, and the result appears in the UI and the PDF. A non-deterministic script is detected; there's a test with `os.urandom`.

**PDF report** (reportlab, using DejaVu fonts so `₹`, `€` and `→` render):

- the approval badge, question, direct answer, metrics table and key findings;
- every chart with its declared title;
- the methodology and a data-quality table;
- the audit trail: attempts with errors, self-corrections, Reviewer verdicts, human decision, token use and reproducibility;
- an appendix with the exact `analysis.py`.

All text is XML-escaped, so LLM output can't inject markup. A failure to build the PDF is shown to the user, and an approved analysis stays approved.

A complete example from a live run (4 charts, `analysis.py`, `results.json`, `metadata.json` and the 8-page `final_report.pdf`) is in `outputs/demo/phase11_live_run/`.

**Self-correction demo (real LLM + real Docker):**

```bash
.venv/Scripts/python -m demo.self_correction_demo
```

For this demo only, the Executor deliberately breaks **one column read** in attempt 1 (`df["order_date"]` → `df["Order_Date"]`). The broken script really runs and fails with a real `KeyError`. The real Coder fixes it, and the fixed script really runs. The injection is disclosed in the Executor's report, the agent log and the UI, and the full transcript is saved under `outputs/demo/`. It is off unless explicitly enabled.

Try the Planner on its own:

```bash
.venv/Scripts/python -m agents.planner "Why did revenue decline in September?"
.venv/Scripts/python -m pytest -m llm -s      # live Planner tests (real API calls)
```

## User interface

`app.py` only composes the page. The rendering lives in `ui/`:

- `sidebar.py`: branding, CSV upload, the sample-dataset button, row/column counts, preview, data-quality summary and reset.
- `components.py`: the workflow stepper, agent-activity timeline, full conversation log, plan, code versions, execution attempts, reviewer verdicts, approval controls, final answer with metrics and charts, and downloads.
- `styles.py`: the CSS. Agent and user text is HTML-escaped before it reaches any raw HTML.

**Workflow stepper:** the steps are Ask, Plan, Code, Run, Self-correct, Review, Approve and Answer. Each step's state comes from what is actually recorded on the run. For example, **Self-correct** only shows ✅ when a failed execution was later followed by a successful one.

**Approval controls:** they only appear when the Reviewer has returned `APPROVED`. **Request changes** requires written feedback.

**Starter questions:** these are built from the uploaded dataset's real columns and date range.

**Session data:** `core/session_manager.py` holds the per-browser-session state. Each session has a folder, `outputs/sessions/<id>/`: the uploaded file goes in `input/`, and each question gets its own `runs/<run_id>/`. Uploading a new dataset clears earlier answers, and **Reset** deletes the session's folder. Folders older than 24 hours are removed when the server starts.

`core/models.py` defines `AnalysisRun`, `AgentEvent`, `ExecutionRecord`, `ReviewRecord` and `FinalAnswer`. The agent workflow writes into these records and the UI only renders them.

## Sample data

`sample_data/sales_2026.csv` has 6,010 synthetic retail orders (Jan–Oct 2026). The columns are
`order_date, region, category, product, units, unit_price, discount`, and `discount` is a decimal
fraction from 0.00 to 0.35. The file includes 10 exact duplicate rows plus a few missing `discount`
and `region` values, so the data-quality checks have something to find. To regenerate it
deterministically, run `python sample_data/generate_sales_data.py`.

## License

Released under the [MIT License](LICENSE). Copyright (c) 2026 krishnaveni-digital.
