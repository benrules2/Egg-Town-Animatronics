"""Python for deep thinking, run where it can't hurt anything: every script
gets a fresh Docker container (sandbox/Dockerfile) with no network, a
read-only filesystem, a nobody user, no capabilities, small memory, CPU and
process limits and a hard timeout, and is thrown away after. Anyone in the
room can ask for anything, so the code is treated as hostile: nothing of
the server's (its .env and Cohere key least of all) is mounted.

A fresh container costs ~0.25s, against seconds for the model calls, and
nothing carries over from one person's question to the next."""

import logging
import shutil
import subprocess
import uuid
from pathlib import Path

log = logging.getLogger("robo-stub")

IMAGE = "medusa-sandbox:1"
# On every sandbox container, so cleanup only ever touches ours (the Docker
# daemon is shared with other projects).
LABEL = "medusa-sandbox"
LIMITS = ["--network", "none", "--read-only", "--tmpfs", "/tmp:size=16m", "--memory", "256m",
          "--memory-swap", "256m", "--cpus", "1", "--pids-limit", "64", "--cap-drop", "ALL",
          "--security-opt", "no-new-privileges", "--user", "65534:65534"]
TIMEOUT_S = 10
# What comes back to the model, at most, per stream.
MAX_OUTPUT = 3000

_ready = False


def _docker(*args: str, timeout: float = 30, **kw) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout, **kw)


def ready() -> bool:
    return _ready


def prepare():
    """Builds the image if it isn't there yet (a minute or so, the first
    time) and clears out any containers a crash left behind. Run once at
    startup, off the main thread; deep thinking offers Python once it's done."""
    global _ready
    if not shutil.which("docker"):
        log.info("no docker: deep thinking won't run Python")
        return
    try:
        stale = _docker("ps", "-aq", "--filter", f"label={LABEL}").stdout.split()
        if stale:
            _docker("rm", "-f", *stale)
        if _docker("image", "inspect", IMAGE).returncode != 0:
            log.info("building the Python sandbox image (%s)...", IMAGE)
            built = _docker("build", "-t", IMAGE, str(Path(__file__).parent / "sandbox"), timeout=600)
            if built.returncode != 0:
                log.warning("couldn't build the Python sandbox: %s", built.stderr.strip()[-300:])
                return
        _ready = True
        log.info("Python sandbox ready")
    except (OSError, subprocess.SubprocessError) as e:
        log.warning("Python sandbox unavailable (%s)", e)


def _cap(text: str) -> str:
    return text if len(text) <= MAX_OUTPUT else text[:MAX_OUTPUT] + f"\n[...{len(text) - MAX_OUTPUT} more characters]"


def run_python(code: str) -> dict:
    """Runs `code` in a fresh sandbox: {"stdout", "stderr", "exit_code"}, or
    {"error"} if it couldn't run or took too long."""
    if not _ready:
        return {"error": "the sandbox isn't available"}
    name = f"{LABEL}-{uuid.uuid4().hex[:12]}"
    try:
        # The code goes in on stdin, never on the command line.
        done = _docker("run", "--rm", "-i", "--name", name, "--label", LABEL, *LIMITS, IMAGE,
                       "python", "-I", "-", input=code, timeout=TIMEOUT_S)
    except subprocess.TimeoutExpired:
        # Killing the docker client leaves the container running: kill it by name.
        _docker("rm", "-f", name)
        return {"error": f"timed out after {TIMEOUT_S} seconds"}
    except (OSError, subprocess.SubprocessError) as e:
        return {"error": str(e)}
    return {"stdout": _cap(done.stdout), "stderr": _cap(done.stderr[-MAX_OUTPUT:]), "exit_code": done.returncode}
