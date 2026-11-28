#!/usr/bin/env bash
# Runs the DataPilot test suite inside a Linux container (local development only).
# See scripts/run_tests_in_docker.ps1 for the explanation. Usage:
#   scripts/run_tests_in_docker.sh                  # offline + docker tests
#   scripts/run_tests_in_docker.sh -m llm -s        # live LLM tests (paid)
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
docker build --quiet --target test -t datapilot-test:latest "$ROOT" >/dev/null
[ "$#" -eq 0 ] && set -- -q -m "not llm"
exec docker run --rm \
    -v "$ROOT:/app" \
    -v /var/run/docker.sock:/var/run/docker.sock \
    -v /tmp/datapilot-tests:/tmp/datapilot-tests \
    -e PYTHONDONTWRITEBYTECODE=1 \
    -w /app \
    datapilot-test:latest \
    python -m pytest -p no:cacheprovider --basetemp=/tmp/datapilot-tests/pytest "$@"
