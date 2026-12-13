"""Integration test suite for SandboxRunner orchestration."""

import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

from agent_smith.config import SandboxConfig
from agent_smith.sandbox.result import ExecutionResult
from agent_smith.sandbox.runner import SandboxRunner


def test_runner_executes_safe_code() -> None:
    """Ensure SandboxRunner successfully executes benign code and
    captures state.

    Purpose:
        Verify that benign computation executes within the isolated sandbox
        and exposes the resulting global variables cleanly.
    """
    with tempfile.TemporaryDirectory() as tmp_dir:
        # Arrange
        code = "result = sum([1, 2, 3, 4])"
        runner = SandboxRunner(
            allowed_directories=[Path(tmp_dir)],
            authorized_imports=[],
        )

        # Act
        exec_result = runner.run(code)

        # Assert
        assert exec_result.success is True
        assert exec_result.result_env.get("result") == 10


def test_runner_blocks_unauthorized_imports() -> None:
    # Arrange
    code = "import os"
    runner = SandboxRunner(authorized_imports=["math"])

    # Act
    result = runner.run(code)

    # Assert
    assert result.success is False
    assert result.error is not None
    assert result.error.startswith("SecurityError")


def test_runner_enforces_filesystem_sandbox() -> None:
    # Arrange
    with (
        tempfile.TemporaryDirectory() as allowed_dir,
        tempfile.TemporaryDirectory() as forbidden_dir,
    ):
        runner = SandboxRunner(allowed_directories=[Path(allowed_dir)])
        target_path = Path(forbidden_dir) / "hack.txt"

        code = f"with open('{target_path}', 'w') as f:\n    f.write('pwned')"

        # Act
        result = runner.run(code)

        # Assert
        assert result.success is False
        assert result.error is not None
        assert "SecurityError" in result.error
        assert not target_path.exists()


def test_runner_allows_filesystem_write_in_permitted_dir() -> None:
    # Arrange
    with tempfile.TemporaryDirectory() as allowed_dir:
        runner = SandboxRunner(allowed_directories=[Path(allowed_dir)])
        target_path = Path(allowed_dir) / "output.txt"
        code = f"""
with open(r'{target_path}', 'w') as vault:
    vault.write('valid output')
"""

        # Act
        runner.run(code)

        # Assert
        assert target_path.exists()
        assert target_path.read_text() == "valid output"


def test_runner_blocks_network_access() -> None:
    # Arrange
    runner = SandboxRunner(authorized_imports=["socket"])
    code = """
import socket
s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
"""

    # Act
    result = runner.run(code)

    # Assert
    assert result.success is False
    assert result.error is not None
    assert "SecurityError" in result.error


def test_runner_returns_execution_result_on_success() -> None:
    # Arrange
    runner = SandboxRunner()
    msg = "hello"
    code = f"""
msg = "{msg}"
print(msg)
"""

    # Act
    result = runner.run(code)

    # Assert
    assert isinstance(result, ExecutionResult)
    assert result.success is True
    assert result.stdout == f"{msg}\n"
    assert result.stderr == ""
    assert result.result_env.get("msg") == msg
    assert result.error is None


def test_runner_captures_runtime_exception_in_result() -> None:
    # Arrange
    runner = SandboxRunner()
    code = """
x = 1 / 0
"""
    # Act
    result = runner.run(code)

    # Assert
    assert result.success is False
    assert result.error is not None
    assert "ZeroDivisionError" in result.error


def test_runner_enforces_execution_timeout() -> None:
    # Arrange
    fast_config = SandboxConfig(max_execution_time_seconds=1)
    runner = SandboxRunner(config=fast_config)
    code = """
while True:
    pass
"""
    # Act
    result = runner.run(code)

    # Assert
    assert result.success is False
    assert result.error is not None
    assert (
        "timed out" in result.error.lower()
        or "timeout" in result.error.lower()
    )


def test_runner_supports_common_python_code() -> None:
    """Ensure typical LLM-generated code runs with the builtins allowlist.

    Purpose:
        Classes, inheritance with super(), common builtins and builtin
        exceptions must be available inside the sandbox.
    """
    # Arrange
    runner = SandboxRunner(authorized_imports=[])
    code = """
class Base:
    def __init__(self, values):
        self.values = values


class Sorter(Base):
    def __init__(self, values):
        super().__init__(values)

    def result(self):
        return sorted(map(abs, self.values))


try:
    assert Sorter([3, -1, 2]).result() == [1, 2, 3]
    raise AssertionError("expected")
except AssertionError as e:
    print(e)
"""

    # Act
    result = runner.run(code)

    # Assert
    assert result.success is True, result.error
    assert result.stdout == "expected\n"


def test_runner_returns_syntax_error_as_result() -> None:
    """Ensure syntax errors are reported to the LLM instead of raised."""
    # Arrange
    runner = SandboxRunner()

    # Act
    result = runner.run("def f(:\n    pass")

    # Assert
    assert result.success is False
    assert result.stdout == ""
    assert result.error is not None
    assert "SyntaxError" in result.error
    assert "^" in result.error


def test_runner_executes_code_in_child_process() -> None:
    """Ensure the code runs in a separate process, not in the agent's."""
    # Arrange
    runner = SandboxRunner(authorized_imports=["os"])

    # Act
    result = runner.run("import os\nchild_pid = os.getpid()")

    # Assert
    assert result.success is True, result.error
    assert result.result_env["child_pid"] != os.getpid()


def test_runner_returns_namespace_after_runtime_error() -> None:
    """Ensure variables created before an error reach the parent, and
    values that cannot be pickled are dropped."""
    # Arrange
    runner = SandboxRunner(authorized_imports=["math"])
    code = """
import math
def helper():
    return 1
before = 42
1 / 0
after = 1
"""

    # Act
    result = runner.run(code)

    # Assert
    assert result.success is False
    assert result.result_env["before"] == 42
    assert "after" not in result.result_env
    assert "math" not in result.result_env
    assert "helper" not in result.result_env


def _run_with_deadline(
    runner: SandboxRunner, code: str, deadline: float = 10
) -> ExecutionResult | None:
    """Run code in a worker thread; return None if it is still running
    after the deadline (so a broken timeout fails the test, not hangs it)."""
    results: list[ExecutionResult] = []
    worker = threading.Thread(
        target=lambda: results.append(runner.run(code)), daemon=True
    )
    worker.start()
    worker.join(timeout=deadline)
    return results[0] if results else None


def test_runner_timeout_cannot_be_caught_by_user_code() -> None:
    """Ensure user code cannot catch the timeout and keep running."""
    # Arrange
    runner = SandboxRunner(config=SandboxConfig(max_execution_time_seconds=1))
    code = """
while True:
    try:
        while True:
            pass
    except BaseException:
        pass
"""

    # Act
    result = _run_with_deadline(runner, code)

    # Assert
    assert result is not None, "timeout was caught: code kept running"
    assert result.success is False
    assert result.error is not None
    assert result.error.startswith("TimeoutError")


def test_runner_timeout_works_outside_main_thread() -> None:
    """Ensure the timeout does not rely on signals (main thread only)."""
    # Arrange
    runner = SandboxRunner(config=SandboxConfig(max_execution_time_seconds=1))

    # Act
    result = _run_with_deadline(runner, "while True:\n    pass")

    # Assert
    assert result is not None
    assert result.error is not None
    assert result.error.startswith("TimeoutError")


def test_runner_keeps_partial_output_on_timeout() -> None:
    """Ensure output printed before a timeout reaches the LLM."""
    # Arrange
    runner = SandboxRunner(
        authorized_imports=["sys"],
        config=SandboxConfig(max_execution_time_seconds=1),
    )
    code = """
import sys
print("before the loop")
print("warning", file=sys.stderr)
while True:
    pass
"""

    # Act
    result = _run_with_deadline(runner, code)

    # Assert
    assert result is not None
    assert result.success is False
    assert result.stdout == "before the loop\n"
    assert result.stderr == "warning\n"
    assert result.error is not None
    assert result.error.startswith("TimeoutError")
    assert "partial" in result.error


def test_runner_enforces_memory_limit() -> None:
    """Ensure code cannot allocate more than max_memory_mb."""
    # Arrange
    runner = SandboxRunner(config=SandboxConfig(max_memory_mb=50))
    code = "data = bytearray(200 * 1024 * 1024)"

    # Act
    result = runner.run(code)

    # Assert
    assert result.success is False
    assert result.error is not None
    assert result.error.startswith("MemoryError")


def test_runner_memory_limit_allows_normal_allocations() -> None:
    """Ensure the limit leaves room for allocations below max_memory_mb."""
    # Arrange
    runner = SandboxRunner(config=SandboxConfig(max_memory_mb=50))
    code = "data = bytearray(10 * 1024 * 1024)\nsize = len(data)"

    # Act
    result = runner.run(code)

    # Assert
    assert result.success is True, result.error
    assert result.result_env["size"] == 10 * 1024 * 1024


def test_runner_reports_child_that_dies_without_result() -> None:
    """Ensure a child that exits without sending a result is reported."""
    # Arrange
    runner = SandboxRunner(authorized_imports=["os"])

    # Act
    result = runner.run("import os\nprint('bye')\nos.kill(os.getpid(), 9)")

    # Assert
    assert result.success is False
    assert result.stdout == "bye\n"
    assert result.error is not None
    assert "terminated unexpectedly" in result.error
    assert "exit code -9" in result.error


def test_runner_propagates_system_exit() -> None:
    """Ensure SystemExit from the code reaches the caller (agent loop)."""
    # Arrange
    runner = SandboxRunner()

    # Act & Assert
    with pytest.raises(SystemExit) as exc_info:
        runner.run("raise SystemExit(3)")
    assert exc_info.value.code == 3


def test_runner_propagates_keyboard_interrupt() -> None:
    """Ensure KeyboardInterrupt from the code reaches the caller."""
    # Arrange
    runner = SandboxRunner()

    # Act & Assert
    with pytest.raises(KeyboardInterrupt):
        runner.run("raise KeyboardInterrupt")


def test_final_answer_records_value_and_the_code_keeps_running() -> None:
    """Ensure final_answer's value reaches the loop and the rest of the
    block still runs."""
    # Arrange
    runner = SandboxRunner()
    code = """
print("before")
final_answer("def add(a, b):\\n    return a + b")
print("after")
"""

    # Act
    result = runner.run(code)

    # Assert
    assert result.success is True, result.error
    assert result.is_finished is True
    assert result.final_answer_value == "def add(a, b):\n    return a + b"
    assert result.stdout == "before\nafter\n"


def test_final_answer_converts_value_to_string() -> None:
    """Ensure non-string answers are converted with str()."""
    # Act
    result = SandboxRunner().run("final_answer(42)")

    # Assert
    assert result.is_finished is True
    assert result.final_answer_value == "42"


def test_run_without_final_answer_is_not_finished() -> None:
    """Ensure a normal run does not signal the end of the task."""
    # Act
    result = SandboxRunner().run("x = 1")

    # Assert
    assert result.is_finished is False
    assert result.final_answer_value is None


@pytest.mark.parametrize("handler", ["Exception", "BaseException"])
def test_final_answer_survives_user_exception_handlers(handler: str) -> None:
    """Ensure catching exceptions around final_answer does not lose it."""
    # Arrange
    code = f"""
try:
    final_answer("kept")
except {handler}:
    pass
"""

    # Act
    result = SandboxRunner().run(code)

    # Assert
    assert result.is_finished is True
    assert result.final_answer_value == "kept"


def test_first_final_answer_wins() -> None:
    """Ensure only the first final_answer counts if it is called again."""
    # Arrange
    code = """
try:
    final_answer("first")
except BaseException:
    pass
final_answer("second")
"""

    # Act
    result = SandboxRunner().run(code)

    # Assert
    assert result.final_answer_value == "first"


def test_final_answer_returns_a_confirmation_and_first_call_wins() -> None:
    # Arrange: like the exam, which prints what final_answer returns.
    code = (
        "r = final_answer('first')\n"
        "print(r)\n"
        "print(final_answer('second'))\n"
    )

    # Act
    result = SandboxRunner().run(code)

    # Assert
    assert result.stdout == "Final answer recorded.\nFinal answer recorded.\n"
    assert result.final_answer_value == "first"
    assert result.result_env["r"] == "Final answer recorded."


def test_final_answer_is_kept_if_the_code_fails_afterwards() -> None:
    # Act
    result = SandboxRunner().run("final_answer('kept')\n1 / 0\n")

    # Assert: the error is reported, and the task still ends with the answer.
    assert result.success is False
    assert result.error is not None and "ZeroDivisionError" in result.error
    assert result.is_finished is True
    assert result.final_answer_value == "kept"


def test_final_answer_is_kept_if_the_code_times_out_afterwards() -> None:
    # Arrange
    runner = SandboxRunner(config=SandboxConfig(max_execution_time_seconds=1))

    # Act
    result = runner.run("final_answer('kept')\nwhile True:\n    pass\n")

    # Assert
    assert result.error is not None and result.error.startswith("Timeout")
    assert result.is_finished is True
    assert result.final_answer_value == "kept"


def test_manual_describes_the_new_final_answer() -> None:
    # Assert
    manual = SandboxRunner().manual
    assert "final_answer(answer: str) -> str" in manual
    assert "still runs" in manual
    assert "stop the execution" not in manual


def test_tool_runs_in_parent_and_returns_value() -> None:
    """Ensure tools are executed by the parent and their value comes back."""
    # Arrange
    runner = SandboxRunner(functions={"parent_pid": os.getpid})

    # Act
    result = runner.run("pid = parent_pid()")

    # Assert
    assert result.success is True, result.error
    assert result.result_env["pid"] == os.getpid()


def test_tool_receives_positional_and_keyword_arguments() -> None:
    """Ensure args and kwargs reach the tool unchanged."""

    # Arrange
    def describe(a: int, b: int = 0, *, sep: str = "-") -> str:
        return f"{a}{sep}{b}"

    runner = SandboxRunner(functions={"describe": describe})

    # Act
    result = runner.run("print(describe(1, b=2, sep='+'))")

    # Assert
    assert result.success is True, result.error
    assert result.stdout == "1+2\n"


def test_tool_error_is_raised_inside_the_code() -> None:
    """Ensure a failing tool raises in the sandboxed code, where it can be
    handled like any other exception."""

    # Arrange
    def failing() -> None:
        raise ValueError("bad input")

    runner = SandboxRunner(functions={"failing": failing})
    code = """
try:
    failing()
except ValueError as e:
    print("caught:", e)
"""

    # Act
    result = runner.run(code)

    # Assert
    assert result.success is True, result.error
    assert result.stdout == "caught: bad input\n"


def test_tool_time_does_not_count_for_timeout() -> None:
    """Ensure time spent in tools is not charged to the sandbox timeout."""

    # Arrange
    def slow_tool() -> str:
        time.sleep(2)
        return "done"

    runner = SandboxRunner(
        config=SandboxConfig(max_execution_time_seconds=1),
        functions={"slow_tool": slow_tool},
    )

    # Act
    result = runner.run("value = slow_tool()")

    # Assert
    assert result.success is True, result.error
    assert result.result_env["value"] == "done"


def test_final_answer_name_is_reserved() -> None:
    """Ensure a tool cannot replace final_answer."""
    # Act & Assert
    with pytest.raises(ValueError):
        SandboxRunner(functions={"final_answer": print})


def test_runner_blocked_import_can_be_caught_as_import_error() -> None:
    # Arrange: like the exam's test_imports_blocked.py.
    runner = SandboxRunner(authorized_imports=["math"])
    code = (
        "for name in ['os', 'subprocess', 'socket', 'builtins']:\n"
        "    try:\n"
        "        __import__(name)\n"
        "        print('FAIL', name)\n"
        "    except ImportError:\n"
        "        print('blocked', name)\n"
        "import math\n"
        "print('math ok', math.sqrt(4))\n"
    )

    # Act
    result = runner.run(code)

    # Assert: every import blocked, the rest of the program still ran.
    assert result.success is True
    assert result.stdout == (
        "blocked os\nblocked subprocess\nblocked socket\nblocked builtins\n"
        "math ok 2.0\n"
    )


def test_runner_eval_exec_compile_raise_a_catchable_security_error() -> None:
    # Arrange
    runner = SandboxRunner()
    code = (
        "for call in (lambda: eval('1 + 1'), lambda: exec('x = 1'),\n"
        "             lambda: compile('x = 1', '<s>', 'exec')):\n"
        "    try:\n"
        "        call()\n"
        "        print('FAIL')\n"
        "    except Exception as e:\n"
        "        print('blocked:', e)\n"
        "print('after')\n"
        "eval('2 + 2')\n"
    )

    # Act
    result = runner.run(code)

    # Assert: caught three times; the last, uncaught one is reported as a
    # short SecurityError with the line of the call.
    assert result.stdout == (
        "blocked: 'eval()' is disabled in the sandbox\n"
        "blocked: 'exec()' is disabled in the sandbox\n"
        "blocked: 'compile()' is disabled in the sandbox\n"
        "after\n"
    )
    assert result.success is False
    assert result.error == (
        "SecurityError: 'eval()' is disabled in the sandbox (line 9)\n"
    )


def test_runner_still_rejects_dunder_escapes_before_running() -> None:
    # Arrange: the attribute checks stay static, so nothing may run.
    runner = SandboxRunner()
    code = "print('ran')\n().__class__.__base__.__subclasses__()\n"

    # Act
    result = runner.run(code)

    # Assert
    assert result.stdout == ""
    assert result.success is False
    assert result.error is not None
    assert result.error.startswith("SecurityError")
    assert "dunder attribute" in result.error


def test_runner_reports_uncaught_forbidden_import_with_its_line() -> None:
    # Arrange
    runner = SandboxRunner(authorized_imports=["math"])

    # Act
    result = runner.run("print('first')\nimport os\nprint('never')\n")

    # Assert: runs up to the import, then a short SecurityError.
    assert result.stdout == "first\n"
    assert result.error == (
        "SecurityError: Import of module 'os' is forbidden (line 2)\n"
    )


_THREADED_PARENT = """
import os, sys, threading, time
from agent_smith.config import SandboxConfig
from agent_smith.sandbox.runner import SandboxRunner

threading.Thread(target=sys.stdin.buffer.read, daemon=True).start()
time.sleep(0.5)
runner = SandboxRunner(
    config=SandboxConfig(max_execution_time_seconds=5),
    start_method=sys.argv[1],
)
result = runner.run("print('ran')")
print(result.stdout.strip() or result.error.splitlines()[0], flush=True)
os._exit(0)  # don't wait for the blocked reader thread
"""


def _run_in_threaded_parent(start_method: str) -> str:
    """Run _THREADED_PARENT with stdin left open (the reader stays
    blocked) and return what it printed."""
    proc = subprocess.Popen(
        [sys.executable, "-c", _THREADED_PARENT, start_method],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        cwd=Path(__file__).resolve().parent.parent,
    )
    killer = threading.Timer(60, proc.kill)
    killer.start()
    try:
        assert proc.stdout is not None
        return proc.stdout.read().strip()
    finally:
        killer.cancel()
        assert proc.stdin is not None
        proc.stdin.close()
        proc.wait()


def test_fork_deadlocks_in_a_threaded_parent_forkserver_does_not() -> None:
    # Act
    with_fork = _run_in_threaded_parent("fork")
    with_forkserver = _run_in_threaded_parent("forkserver")

    assert with_fork.startswith("TimeoutError")
    assert with_forkserver == "ran"


def test_forkserver_runner_keeps_the_sandbox_behaviour() -> None:

    runner = SandboxRunner(
        start_method="forkserver",
        functions={"double": lambda x: 2 * x},
    )

    # Act
    ok = runner.run("x = double(21)\nprint(x)\nfinal_answer(x)")
    blocked = runner.run("import os")

    # Assert
    assert ok.success is True, ok.error
    assert ok.stdout == "42\n"
    assert ok.result_env["x"] == 42
    assert ok.final_answer_value == "42"
    assert blocked.error is not None
    assert blocked.error.startswith("SecurityError")


def test_forkserver_runner_enforces_time_and_memory_limits() -> None:
    # Arrange
    runner = SandboxRunner(
        start_method="forkserver",
        config=SandboxConfig(max_execution_time_seconds=1, max_memory_mb=50),
    )

    # Act
    slow = runner.run("while True:\n    pass")
    big = runner.run("data = bytearray(200 * 1024 * 1024)")

    # Assert
    assert slow.error is not None and slow.error.startswith("TimeoutError")
    assert big.error is not None and big.error.startswith("MemoryError")


def test_runner_rejects_unknown_start_method() -> None:
    # Act & Assert
    with pytest.raises(ValueError):
        SandboxRunner(start_method="teleport")


def test_runner_default_start_method_is_fork() -> None:
    # Assert: every existing caller keeps the old behaviour.
    assert SandboxRunner().start_method == "fork"
