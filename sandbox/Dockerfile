# DataPilot code-execution sandbox.
# Runs ONE AI-generated script per container, then the container is removed.
# Isolation is applied at `docker run` time by core/sandbox.py:
#   --network none --read-only --cap-drop ALL --security-opt no-new-privileges
#   --user 10001:10001 --memory/--cpus/--pids-limit, tmpfs /tmp, timeout + kill
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONHASHSEED=0 \
    MPLBACKEND=Agg \
    MPLCONFIGDIR=/tmp/matplotlib \
    HOME=/tmp

COPY requirements.txt /tmp/requirements.txt
RUN pip install -r /tmp/requirements.txt \
    && rm /tmp/requirements.txt \
    # Remove pip/setuptools from the runtime image: generated code has no reason to install anything.
    && (pip uninstall -y pip setuptools wheel 2>/dev/null || true)
# Matplotlib needs a writable cache dir; /tmp is a size-limited tmpfs at run time (rootfs is read-only).

RUN groupadd --gid 10001 sandbox \
    && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin sandbox \
    && mkdir -p /data /workspace /output /opt/sandbox

COPY executor.py /opt/sandbox/executor.py
# Records each saved chart's real title/axis labels for the Reviewer (see sandbox/sitecustomize.py).
COPY sitecustomize.py /usr/local/lib/python3.12/site-packages/sitecustomize.py
COPY datapilot.mplstyle /opt/sandbox/datapilot.mplstyle
RUN chmod 0555 /opt/sandbox/executor.py \
    && chmod 0444 /usr/local/lib/python3.12/site-packages/sitecustomize.py /opt/sandbox/datapilot.mplstyle

USER 10001:10001
WORKDIR /output
ENTRYPOINT ["python", "/opt/sandbox/executor.py"]
CMD ["/workspace/analysis.py"]
