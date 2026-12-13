"""Tests for the interactive sandbox (uv run sandbox)."""

import io
from collections.abc import Callable, Iterable
from pathlib import Path

import pytest

from agent_smith.sandbox.cli import (
    main,
    parse_args,
    read_snippet,
    repl,
    run_script,
)
from agent_smith.sandbox.runner import SandboxRunner

EXAM_LIKE_SCRIPT = (
    "# Test: piped script\n"
    "import math\n"
    "\n"
    "def area(r):\n"
    "    value = math.pi * r ** 2\n"
    "\n"
    "    return round(value, 2)\n"
    "\n"
    "try:\n"
    "    1 / 0\n"
    "\n"
    "except ZeroDivisionError:\n"
    "    print('caught')\n"
    "\n"
    "print('area:', area(1))\n"
    "print('=== PIPED SCRIPT OK ===')"
)


def fake_input(lines: Iterable[str]) -> Callable[[str], str]:
    """An input() that returns the given lines, then raises EOFError."""
    pending = iter(lines)

    def read(prompt: str) -> str:
        try:
            return next(pending)
        except StopIteration:
            raise EOFError from None

    return read


def test_parse_args_reads_config_and_mcp_options() -> None:

    args = parse_args(["conf.json", "--mcp-stdio", "python tools.py"])

    assert str(args.config) == "conf.json"
    assert args.mcp_stdio == "python tools.py"
    assert args.mcp_server is None


def test_parse_args_rejects_both_mcp_options() -> None:

    with pytest.raises(SystemExit):
        parse_args(["--mcp-stdio", "x", "--mcp-server", "http://h/mcp"])


def test_read_snippet_reads_until_an_empty_line() -> None:

    read = fake_input(["import math", "x = math.sqrt(4)", "", "other"])

    snippet = read_snippet(read)

    assert snippet == "import math\nx = math.sqrt(4)\n"


def test_read_snippet_returns_exit_at_once() -> None:

    read = fake_input(["exit", "never read"])

    assert read_snippet(read) == "exit"


def test_repl_runs_each_snippet_in_a_fresh_sandbox(
    capsys: pytest.CaptureFixture[str],
) -> None:

    read = fake_input(
        ["x = 20", "", "print(x + 1)", "", "exit", "print('no')", ""]
    )

    repl(SandboxRunner(), read)

    output = capsys.readouterr()
    assert "NameError" in output.err
    assert output.out == ""


def test_repl_reports_errors_and_goes_on(
    capsys: pytest.CaptureFixture[str],
) -> None:

    read = fake_input(
        ["import os", "", "1 / 0", "", "print('still here')", ""]
    )

    repl(SandboxRunner(), read)

    output = capsys.readouterr()
    assert "SecurityError" in output.err
    assert "ZeroDivisionError" in output.err
    assert "still here" in output.out


def test_repl_prints_final_answer(capsys: pytest.CaptureFixture[str]) -> None:

    read = fake_input(["final_answer(42)", ""])

    repl(SandboxRunner(), read)

    assert "Final answer: 42" in capsys.readouterr().out


def test_run_script_runs_the_whole_input_as_one_program(
    capsys: pytest.CaptureFixture[str],
) -> None:

    status = run_script(SandboxRunner(), EXAM_LIKE_SCRIPT)

    output = capsys.readouterr()
    assert status == 0
    assert output.out == "caught\narea: 3.14\n=== PIPED SCRIPT OK ===\n"
    assert output.err == ""


def test_run_script_reports_errors_with_exit_status_1(
    capsys: pytest.CaptureFixture[str],
) -> None:

    status = run_script(SandboxRunner(), "print('before')\n1 / 0\n")

    output = capsys.readouterr()
    assert status == 1
    assert output.out == "before\n"
    assert "ZeroDivisionError" in output.err


def test_run_script_ignores_empty_input(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Act / Assert
    assert run_script(SandboxRunner(), "\n  \n") == 0
    assert capsys.readouterr().out == ""


def test_main_runs_piped_stdin_as_a_script(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.stdin", io.StringIO(EXAM_LIKE_SCRIPT))

    main([])

    out = capsys.readouterr().out
    assert out == "caught\narea: 3.14\n=== PIPED SCRIPT OK ===\n"


def test_main_exits_with_status_1_when_the_piped_script_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.stdin", io.StringIO("raise ValueError('x')\n"))

    with pytest.raises(SystemExit) as exc_info:
        main([])
    assert exc_info.value.code == 1


def test_main_keeps_the_repl_for_a_terminal(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:

    class FakeTerminal(io.StringIO):
        def isatty(self) -> bool:
            return True

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.stdin", FakeTerminal("print('hi')\n\n"))

    main([])

    out = capsys.readouterr().out
    assert "=== Agent Smith Sandbox ===" in out
    assert ">>> " in out
    assert "hi" in out
