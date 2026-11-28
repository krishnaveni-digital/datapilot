<#
Runs the DataPilot test suite inside a Linux container (LOCAL DEVELOPMENT ONLY).

Why: on Windows machines where Smart App Control blocks unsigned Python extension modules
(WinError 4551), tests cannot run with a local Python. The container matches the VPS environment.

What it does:
  * builds the `test` target of ./Dockerfile (Python 3.12 + pinned deps + pytest),
  * bind-mounts this source folder at /app (edits apply without rebuilding),
  * mounts the Docker socket so tests marked `docker` can start sandbox containers
    (the PRODUCTION app container never gets the socket - see docker-compose.yml),
  * uses /tmp/datapilot-tests for test work dirs at the SAME path for the test container and the
    Docker engine, so sandbox bind mounts resolve.

Usage (from the project folder):
  powershell -ExecutionPolicy Bypass -File scripts\run_tests_in_docker.ps1            # offline + docker tests
  powershell -ExecutionPolicy Bypass -File scripts\run_tests_in_docker.ps1 -m llm -s  # live LLM tests (paid)
  powershell -ExecutionPolicy Bypass -File scripts\run_tests_in_docker.ps1 tests/test_outputs.py -q
#>
param([Parameter(ValueFromRemainingArguments = $true)][string[]]$PytestArgs)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
docker build --quiet --target test -t datapilot-test:latest $root | Out-Null
if (-not $PytestArgs -or $PytestArgs.Count -eq 0) { $PytestArgs = @("-q", "-m", "not llm") }

docker run --rm `
    -v "${root}:/app" `
    -v /var/run/docker.sock:/var/run/docker.sock `
    -v /tmp/datapilot-tests:/tmp/datapilot-tests `
    -e PYTHONDONTWRITEBYTECODE=1 `
    -w /app `
    datapilot-test:latest `
    python -m pytest -p no:cacheprovider --basetemp=/tmp/datapilot-tests/pytest @PytestArgs
exit $LASTEXITCODE
