"""In-container launcher for AI-generated analysis scripts.

Runs INSIDE the sandbox container (never on the host). The container itself
provides the isolation (no network, read-only rootfs, non-root, cgroup
limits); this launcher adds per-process rlimits and then replaces itself with
the analysis script so nothing of the launcher remains in the process.

Usage (container CMD):  python /opt/sandbox/executor.py /workspace/analysis.py
"""
import os
import resource
import sys

MAX_FILE_BYTES = 25 * 1024 * 1024     # largest single file the script may write
MAX_OPEN_FILES = 256
MAX_CPU_SECONDS = 600                # hard backstop; the host enforces the real (shorter) timeout


def _limit(res: int, value: int) -> None:
    soft, hard = resource.getrlimit(res)
    new_hard = value if hard == resource.RLIM_INFINITY else min(value, hard)
    resource.setrlimit(res, (min(value, new_hard), new_hard))


def main() -> None:
    if len(sys.argv) != 2:
        print("usage: executor.py <script.py>", file=sys.stderr)
        sys.exit(2)
    script = sys.argv[1]
    if not os.path.isfile(script):
        print(f"script not found: {script}", file=sys.stderr)
        sys.exit(2)

    _limit(resource.RLIMIT_FSIZE, MAX_FILE_BYTES)
    _limit(resource.RLIMIT_NOFILE, MAX_OPEN_FILES)
    _limit(resource.RLIMIT_CORE, 0)
    _limit(resource.RLIMIT_CPU, MAX_CPU_SECONDS)
    # Files/dirs the script creates in /output must be removable by the app's (different) uid.
    os.umask(0o000)
    os.chdir("/output")

    # -s: no user site-packages   -P: script dir not prepended to sys.path   -B: no .pyc files
    # (Not -I: that would also ignore PYTHONHASHSEED, which we pin for reproducible output ordering.
    #  The container environment is fully controlled by the host, so PYTHON* vars are trusted.)
    os.execv(sys.executable, [sys.executable, "-s", "-P", "-B", script])


if __name__ == "__main__":
    main()
