#!/usr/bin/env bash
# Verifies a running DataPilot Docker Compose stack: health, isolation, secrets, networking and a real
# sandbox job through the runner. Safe to run on the VPS. Never prints secret values.
#
#   bash scripts/verify_deployment.sh          # checks + sandbox job (no OpenAI calls)
#   bash scripts/verify_deployment.sh --llm    # also a full live analysis (costs ~1-2 cents)
set -uo pipefail
export MSYS_NO_PATHCONV=1   # Git Bash on Windows: don't rewrite container paths
cd "$(dirname "${BASH_SOURCE[0]}")/.." || exit 1

PASS=0; FAIL=0
ok()   { echo "  [PASS] $1"; PASS=$((PASS+1)); }
bad()  { echo "  [FAIL] $1"; FAIL=$((FAIL+1)); }
check(){ if eval "$2" >/dev/null 2>&1; then ok "$1"; else bad "$1"; fi; }
dc()   { docker compose "$@"; }

PORT="$(grep -E '^APP_PORT=' .env 2>/dev/null | cut -d= -f2)"; PORT="${PORT:-8501}"

echo "== Services"
for s in app sandbox-runner; do
  st="$(docker inspect -f '{{.State.Health.Status}}' "$(dc ps -q "$s")" 2>/dev/null)"
  [ "$st" = "healthy" ] && ok "$s is healthy" || bad "$s health = ${st:-not running}"
done
check "app answers on 127.0.0.1:${PORT}" "curl -fsS http://127.0.0.1:${PORT}/_stcore/health"

echo "== App container isolation"
check "app runs as uid 10000 (non-root)"          "[ \"\$(dc exec -T app id -u)\" = 10000 ]"
check "app has NO Docker socket"                   "dc exec -T app sh -c '! test -e /var/run/docker.sock'"
check "app root filesystem is read-only"           "dc exec -T app sh -c '! touch /app/.rw_probe 2>/dev/null'"
check "app has no Linux capabilities"              "dc exec -T app sh -c 'grep -q \"^CapEff:[[:space:]]*0000000000000000\" /proc/self/status'"
check "app can read the OpenAI key secret"         "dc exec -T app python -c \"from config import Settings; import sys; sys.exit(0 if Settings().openai_api_key else 1)\""
check "app reaches the runner (internal network)"  "dc exec -T app python -c \"import urllib.request; urllib.request.urlopen('http://sandbox-runner:8800/health', timeout=5)\""
check "app port bound to localhost only"           "dc port app 8501 | grep -q '^127.0.0.1:'"

echo "== Runner isolation"
check "runner has NO OpenAI key in its environment" "dc exec -T sandbox-runner sh -c '! env | grep -qi openai'"
check "runner has NO secrets mounted"               "dc exec -T sandbox-runner sh -c '! test -e /run/secrets/openai_api_key'"
check "runner has only CAP_CHOWN (nothing else)"    "dc exec -T sandbox-runner sh -c 'grep -q \"^CapEff:[[:space:]]*0000000000000001\" /proc/self/status'"
check "data folder is writable by the app"         "dc exec -T app sh -c 'touch \"\$OUTPUT_DIR/.write_probe\" && rm \"\$OUTPUT_DIR/.write_probe\"'"
check "runner port is NOT published"                "[ \"\$(docker inspect -f '{{json .HostConfig.PortBindings}}' \$(dc ps -q sandbox-runner))\" = '{}' ]"
check "runner has NO internet access"               "dc exec -T sandbox-runner python -c \"import urllib.request,sys
try:
    urllib.request.urlopen('https://api.openai.com', timeout=5); sys.exit(1)
except Exception: sys.exit(0)\""
check "runner rejects requests without the token"   "dc exec -T app python -c \"import httpx,sys; r=httpx.post('http://sandbox-runner:8800/run', json={'dataset_dir':'/x','job_dir':'/y'}); sys.exit(0 if r.status_code==401 else 1)\""

echo "== End-to-end sandbox job through the runner (no LLM)"
if dc exec -T app python - <<'PY'
import shutil, sys, tempfile
from pathlib import Path
from config import get_settings
from core.sandbox import collect_artifacts, get_sandbox, prepare_job
s = get_settings()
base = s.sessions_dir / "_verify"
shutil.rmtree(base, ignore_errors=True)
(base / "input").mkdir(parents=True)
(base / "input" / "d.csv").write_text("units,unit_price,discount\n2,10,0.1\n1,5,0\n")
code = ('import json, matplotlib\nmatplotlib.use("Agg")\nimport matplotlib.pyplot as plt\nimport pandas as pd\n'
        'df = pd.read_csv("/data/d.csv")\nrev = float((df.units*df.unit_price*(1-df.discount)).sum())\n'
        'fig, ax = plt.subplots(); ax.bar(["a"], [rev]); ax.set_title("Revenue"); ax.set_xlabel("x"); '
        'ax.set_ylabel("Revenue (USD)")\nimport os; os.makedirs("/output/charts", exist_ok=True)\n'
        'fig.savefig("/output/charts/r.png")\njson.dump({"metrics": {"revenue_usd": rev}}, open("/output/results.json","w"))\n'
        'print("revenue", rev)\n')
job = prepare_job(code, base / "input", base / "job")
res = get_sandbox(s).run(job)
art = collect_artifacts(job.output_dir)
ok = res.succeeded and art.results == {"metrics": {"revenue_usd": 23.0}} and [p.name for p in art.charts] == ["r.png"]
print(f"    sandbox exit={res.exit_code} {res.duration_s}s results={art.results} charts={[p.name for p in art.charts]}")
shutil.rmtree(base, ignore_errors=True)
sys.exit(0 if ok else 1)
PY
then ok "runner executed a job in a sandbox; app collected results.json + chart"; else bad "end-to-end sandbox job"; fi
check "no sandbox containers left behind" "[ -z \"\$(docker ps -aq --filter label=datapilot.sandbox)\" ]"

if [ "${1:-}" = "--llm" ]; then
  echo "== Live analysis inside the app container (real OpenAI + sandbox via runner)"
  if dc exec -T app python -m demo.self_correction_demo; then ok "live self-correcting analysis"; else bad "live analysis"; fi
fi

echo
echo "Result: ${PASS} passed, ${FAIL} failed"
[ "$FAIL" -eq 0 ]
