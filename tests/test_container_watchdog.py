"""Tests for the `kill -9` container watchdog.
"""

import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Iterator

import pytest

from agent_smith.orchestrator.container_watchdog import start_watchdog

CONTAINER = "agent_smith_test_box"


def _wait_for(condition: Callable[[], bool], timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.1)
    return False


def _docker_calls(log: Path) -> list[str]:
    if not log.exists():
        return []
    return log.read_text(encoding="utf-8").splitlines()


@pytest.fixture
def fake_agent() -> Iterator["subprocess.Popen[bytes]"]:
    """A stand-in for the agent process."""
    agent = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"]
    )
    yield agent
    if agent.poll() is None:
        agent.kill()
    agent.wait()


def test_watchdog_removes_the_container_after_kill_9(
    fake_docker: Path, fake_agent: "subprocess.Popen[bytes]"
) -> None:

    watchdog = start_watchdog(CONTAINER, agent_pid=fake_agent.pid)
    assert watchdog is not None

    os.kill(fake_agent.pid, signal.SIGKILL)

    assert _wait_for(
        lambda: f"rm -f {CONTAINER}" in _docker_calls(fake_docker)
    )
    assert _docker_calls(fake_docker) == [
        f"kill {CONTAINER}", f"rm -f {CONTAINER}",
    ]
    assert watchdog.wait(timeout=10) == 0


def test_watchdog_waits_while_the_agent_lives_in_its_own_session(
    fake_docker: Path, fake_agent: "subprocess.Popen[bytes]"
) -> None:

    watchdog = start_watchdog(CONTAINER, agent_pid=fake_agent.pid)
    assert watchdog is not None

    time.sleep(2.5)

    assert _docker_calls(fake_docker) == []
    assert watchdog.poll() is None
    assert os.getsid(watchdog.pid) != os.getsid(fake_agent.pid)
    assert os.getpgid(watchdog.pid) != os.getpgid(fake_agent.pid)

    fake_agent.kill()
    fake_agent.wait()
    assert watchdog.wait(timeout=10) == 0
