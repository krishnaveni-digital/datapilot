# DataPilot - Streamlit application image (NOT the code sandbox; that is sandbox/Dockerfile).
#
#   docker build --target runtime -t datapilot-app:latest .     # production app (non-root, no Docker access)
#   docker build --target test    -t datapilot-test:latest .    # + pytest/git, used by scripts/run_tests_in_docker.*
#
# Secrets are never baked in: .dockerignore excludes .env and secrets/. The OpenAI key is provided at run time
# (Docker Compose secret / env), and only to this container - never to the sandbox.

# ---------------------------------------------------------------- base: Python + pinned app dependencies
FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    MPLBACKEND=Agg
WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

# ---------------------------------------------------------------- runtime: the production app
FROM base AS runtime
RUN groupadd --gid 10000 datapilot \
    && useradd --uid 10000 --gid 10000 --create-home --shell /usr/sbin/nologin datapilot
COPY --chown=datapilot:datapilot . /app
RUN mkdir -p /app/outputs && chown -R datapilot:datapilot /app/outputs
USER datapilot
EXPOSE 8501
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8501/_stcore/health', timeout=4).status == 200 else 1)"
CMD ["streamlit", "run", "app.py", "--server.address=0.0.0.0", "--server.port=8501"]

# ---------------------------------------------------------------- runner: the internal sandbox-runner service
# The ONLY container that gets /var/run/docker.sock. It contains just the modules it needs (no agents, no UI,
# no API key) and is reachable only on the internal Compose network. See docker-compose.yml and docs/SECURITY.md.
FROM base AS runner
COPY config.py /app/config.py
COPY core/__init__.py core/sandbox.py /app/core/
COPY utils/__init__.py utils/logging_config.py utils/security.py utils/helpers.py /app/utils/
COPY sandbox/__init__.py sandbox/runner_service.py /app/sandbox/
EXPOSE 8800
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8800/health', timeout=4).status == 200 else 1)"
CMD ["uvicorn", "sandbox.runner_service:app", "--host", "0.0.0.0", "--port", "8800", "--no-access-log"]

# ---------------------------------------------------------------- test: dev/test tooling (local only)
FROM base AS test
RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/* \
    && git config --system --add safe.directory /app
COPY requirements-dev.txt .
RUN pip install -r requirements-dev.txt
# Source is bind-mounted at /app by the test runner (edits apply without rebuilding).
CMD ["python", "-m", "pytest", "-q"]
