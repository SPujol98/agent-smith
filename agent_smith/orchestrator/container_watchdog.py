import os
import signal
import subprocess
import sys
import time
from typing import List, Optional


POLL_INTERVAL_SECONDS = 1.0
DOCKER_TIMEOUT_SECONDS = 60


def _process_start_time(pid: int) -> Optional[str]:
    """Start time of `pid` (field 22 of /proc/<pid>/stat, Linux).

    Recorded when the watchdog starts so a *new* process that later reuses
    the same PID is not mistaken for the agent. Returns None when /proc is
    not available (non-Linux) or the process does not exist.
    """
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8") as f:
            stat = f.read()
    except OSError:
        return None

    fields = stat.rsplit(")", 1)[-1].split()
    return fields[19] if len(fields) > 19 else None


def _is_alive(pid: int, start_time: Optional[str]) -> bool:
    """True while the agent process with this PID is still running."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:

        return False
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8") as f:
            stat = f.read()
    except OSError:

        return True
    fields = stat.rsplit(")", 1)[-1].split()

    if fields and fields[0] in ("Z", "X"):
        return False

    if start_time is not None and len(fields) > 19:
        return fields[19] == start_time
    return True


def _docker(args: List[str]) -> None:
    try:
        subprocess.run(
            ["docker", *args],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=DOCKER_TIMEOUT_SECONDS,
        )
    except (subprocess.TimeoutExpired, OSError):
        pass


def remove_container(container_name: str) -> None:
    """Remove the container as fast as possible.

    `docker kill` first: it sends SIGKILL right away. `docker rm -f` alone
    waits ~10 s on Podman, because the container's PID 1 (`sleep infinity`)
    ignores SIGTERM. Then `docker rm -f` removes it. Both are harmless if
    the container is already gone.
    """
    _docker(["kill", container_name])
    _docker(["rm", "-f", container_name])


def watch(agent_pid: int, container_name: str) -> None:
    """Block until the agent dies, then remove its container."""
    start_time = _process_start_time(agent_pid)
    while _is_alive(agent_pid, start_time):
        time.sleep(POLL_INTERVAL_SECONDS)
    remove_container(container_name)


def start_watchdog(
    container_name: str, agent_pid: Optional[int] = None
) -> Optional["subprocess.Popen[bytes]"]:
    """Start the watchdog for `container_name` in a separate session.

    `agent_pid` defaults to the calling process. Returns the Popen handle,
    or None if the watchdog could not be started. In that case the run
    goes on: only `kill -9` cleanup is lost, signals are still handled by
    the agent itself.
    """
    pid = agent_pid if agent_pid is not None else os.getpid()
    try:
        return subprocess.Popen(
            [
                sys.executable,
                os.path.abspath(__file__),
                str(pid),
                container_name,
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
        )
    except OSError as e:
        print(f"[Warning] Could not start the container watchdog: {e}")
        return None


def main(argv: List[str]) -> int:
    if len(argv) != 3:
        print(
            "usage: container_watchdog.py <agent_pid> <container_name>",
            file=sys.stderr,
        )
        return 2
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, signal.SIG_IGN)
    watch(int(argv[1]), argv[2])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
