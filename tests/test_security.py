"""Security test suite for the Agent_Smith execution sandbox.

This module validates that the sandbox enforces strict isolation across:
1. Static code analysis (AST validation of imports and dynamic calls).
2. Filesystem boundaries (directory restriction and traversal prevention).
3. Runtime built-in namespace sanitization.
4. Network isolation (blocking outbound sockets and ensuring
state restoration).
"""

import builtins
import socket
import tempfile
from pathlib import Path

import pytest

from agent_smith.sandbox.security import (
    BuiltinsGuard,
    FileSystemGuard,
    ImportSecurityError,
    NetworkGuard,
    SecurityError,
    validate_code_security,
)


def test_ast_validator_allows_safe_code() -> None:
    """Ensure safe Python code with whitelisted imports passes AST validation.

    Purpose:
        Verify that benign code does not trigger false positives when its
        imported modules are explicitly present in the authorized imports list.
    """
    # Arrange
    safe_code = """
import math

def calculate_area(radius):
    return math.pi * (radius ** 2)

result = calculate_area(5)
"""
    authorized_imports = ["math"]

    # Act & Assert
    # If no SecurityError is raised, the validation succeeded as expected.
    validate_code_security(safe_code, authorized_imports)


def test_ast_validator_blocks_forbidden_imports() -> None:
    """Ensure scripts attempting to import unauthorized modules are blocked.

    Purpose:
        Verify that the AST visitor catches non-whitelisted modules
        (such as 'subprocess') and immediately raises a SecurityError before
        the code reaches the runtime engine.
    """
    # Arrange
    forbidden_code = """
from subprocess import Popen
"""
    authorized_imports = ["math"]

    # Act & Assert
    with pytest.raises(SecurityError):
        validate_code_security(forbidden_code, authorized_imports)


def test_ast_validator_blocks_eval_exec() -> None:
    """Ensure direct invocations of 'eval' and 'exec' are blocked
    at parse time.

    Purpose:
        Prevent arbitrary dynamic code evaluation. The AST visitor inspects
        Call nodes and rejects any invocation of dangerous
        meta-programming primitives.
    """
    # Arrange
    eval_code = "eval('1 + 1')"
    exec_code = "exec('x = 42')"
    authorized_imports = ["math"]

    # Act & Assert
    with pytest.raises(SecurityError):
        validate_code_security(eval_code, authorized_imports)

    with pytest.raises(SecurityError):
        validate_code_security(exec_code, authorized_imports)


def test_filesystem_guard_allows_safe_path() -> None:
    """Ensure file operations inside the authorized directory succeed.

    Purpose:
        Verify that FileSystemGuard allows opening and reading files
        that reside strictly within the designated sandbox folder.
    """
    # Arrange
    with tempfile.TemporaryDirectory() as tmp_dir:
        guard = FileSystemGuard(allowed_directories=[tmp_dir])
        test_file = Path(tmp_dir) / "sample.txt"
        test_file.write_text("hello sandbox")

        # Act
        with guard.open(test_file, "r") as f:
            content = f.read()

        # Assert
        assert content == "hello sandbox"


def test_filesystem_guard_blocks_traversal() -> None:
    """Ensure directory traversal attacks (e.g., using '../') are blocked.

    Purpose:
        Verify that canonical path resolution detects relative escapes
        attempting to access parent directories outside the allowed boundaries.
    """
    # Arrange
    with tempfile.TemporaryDirectory() as tmp_dir:
        guard = FileSystemGuard(allowed_directories=[tmp_dir])
        traversal_path = Path(tmp_dir) / ".." / "secret.txt"

        # Act & Assert
        with pytest.raises(SecurityError):
            guard.open(traversal_path, "r")


def test_builtins_guard_sanitizes_namespace() -> None:
    """Ensure hazardous built-in functions are removed while safe utilities
    remain.

    Purpose:
        Verify that the execution namespace is stripped of hazardous primitives
        like '__import__', 'eval', and 'exec', while preserving standard
        utilities (like 'len' and 'range') alongside the guarded 'open'
        implementation.
    """
    # Arrange
    with tempfile.TemporaryDirectory() as tmp_dir:
        fs_guard = FileSystemGuard(allowed_directories=[tmp_dir])
        guard = BuiltinsGuard(file_system_guard=fs_guard)

        # Act
        safe_builtins = guard.build_builtins()

        # Assert: Dangerous primitives are banned.

        for name in ("eval", "exec"):
            assert safe_builtins[name] is not getattr(builtins, name)
            with pytest.raises(SecurityError, match="disabled"):
                safe_builtins[name]("1 + 1")

        # Assert: Essential safe utilities remain available
        assert "len" in safe_builtins
        assert "range" in safe_builtins
        assert "open" in safe_builtins
        assert "__import__" in safe_builtins


def test_network_guard_blocks_sockets() -> None:
    """Ensure outbound network socket creation is intercepted
    within the sandbox.

    Purpose:
        Verify that entering the NetworkGuard context patches 'socket.socket'
        so any attempt to initialize a network endpoint raises a SecurityError.
    """
    # Arrange & Act & Assert
    with NetworkGuard():
        with pytest.raises(SecurityError):
            socket.socket()


def test_network_guard_restores_socket() -> None:
    """Ensure native socket capabilities are restored after
    exiting NetworkGuard.

    Purpose:
        Verify that the context manager cleanly restores the original
        'socket.socket' constructor upon exit, preventing side effects on the
        host process or other tests.
    """
    # Arrange & Act
    with NetworkGuard():
        pass

    # Assert: Default socket creation works normally again
    s = socket.socket()
    assert s is not None
    s.close()


def test_builtins_guard_uses_strict_allowlist() -> None:
    """Ensure BuiltinsGuard builds a namespace based strictly on an allowlist.

    Purpose:
        Verify that dangerous reflection and meta-programming primitives
        (e.g., 'globals', 'vars', 'getattr', 'breakpoint', 'input') are omitted
        from the execution namespace, while essential safe builtins,
        '__build_class__', and standard exceptions are present.
    """
    # Arrange
    with tempfile.TemporaryDirectory() as tmp_dir:
        fs_guard = FileSystemGuard(allowed_directories=[tmp_dir])
        guard = BuiltinsGuard(file_system_guard=fs_guard)

        # Act
        safe_builtins = guard.build_builtins()

        # Assert: Forbidden reflection/meta-programming builtins are absent
        forbidden_primitives = [
            "globals",
            "locals",
            "vars",
            "getattr",
            "setattr",
            "delattr",
            "breakpoint",
            "input",
            "help",
        ]
        for name in forbidden_primitives:
            assert name not in safe_builtins

        assert safe_builtins["compile"] is not builtins.compile
        with pytest.raises(SecurityError, match="disabled"):
            safe_builtins["compile"]("x = 1", "<string>", "exec")

        # Assert: Safe utilities, runtime setup, and exceptions are present
        assert "len" in safe_builtins
        assert "range" in safe_builtins
        assert "__build_class__" in safe_builtins
        assert "ValueError" in safe_builtins
        assert "TypeError" in safe_builtins


def test_ast_validator_blocks_dunder_and_frame_attributes() -> None:
    """Ensure code attempting attribute introspection or frame walking
    is blocked.

    Purpose:
        Verify that AST validation catches attempts to access introspective
        dunder attributes (e.g., '__class__', '__subclasses__') and execution
        frame attributes (e.g., 'gi_frame', 'f_globals'),
        raising a SecurityError.
    """
    # Arrange
    class_escape_code = "(1).__class__.__base__.__subclasses__()"
    frame_escape_code = "(x for x in []).gi_frame.f_globals"
    authorized_imports: list[str] = []

    # Act & Assert
    with pytest.raises(SecurityError):
        validate_code_security(class_escape_code, authorized_imports)

    with pytest.raises(SecurityError):
        validate_code_security(frame_escape_code, authorized_imports)


def test_ast_validator_allows_whitelisted_dunder_attributes() -> None:
    """Ensure standard whitelisted dunder attributes in user classes
    pass AST analysis.

    Purpose:
        Verify that legitimate Object-Oriented Python patterns (like '__init__'
        and '__len__') are allowed by the AST validator and do not trigger
        false positives.
    """
    # Arrange
    legitimate_code = """
class Counter:
    def __init__(self, start: int = 0) -> None:
        self.count = start

    def __len__(self) -> int:
        return self.count
"""
    authorized_imports: list[str] = []

    # Act & Assert
    # If no SecurityError is raised, standard OOP dunders passed successfully
    validate_code_security(legitimate_code, authorized_imports)


def test_safe_import_blocks_relative_imports_at_runtime() -> None:
    """Ensure the runtime __import__ rejects relative imports.

    Purpose:
        Call the guarded __import__ directly, without the AST validator, to
        check the runtime barrier on its own.
    """
    # Arrange
    with tempfile.TemporaryDirectory() as tmp_dir:
        guard = BuiltinsGuard(
            file_system_guard=FileSystemGuard([tmp_dir]),
            authorized_imports=["math"],
        )
        safe_import = guard.build_builtins()["__import__"]

        # Act & Assert
        assert safe_import("math").sqrt(4) == 2.0
        with pytest.raises(SecurityError):
            safe_import("math", level=1)
        with pytest.raises(SecurityError):
            safe_import("os")


def test_builtins_guard_includes_all_builtin_exceptions() -> None:
    """Ensure every builtin exception class is available in the sandbox."""
    # Arrange
    with tempfile.TemporaryDirectory() as tmp_dir:
        guard = BuiltinsGuard(file_system_guard=FileSystemGuard([tmp_dir]))

        # Act
        safe_builtins = guard.build_builtins()

        # Assert
        for name in (
            "AssertionError",
            "StopIteration",
            "RuntimeError",
            "NotImplementedError",
            "SystemExit",
            "KeyboardInterrupt",
        ):
            assert name in safe_builtins
        assert "sorted" in safe_builtins
        assert safe_builtins["open"] is not builtins.open


def test_validator_runtime_mode_leaves_imports_and_calls_to_runtime() -> None:
    """[FIX G2] check_imports=False skips imports and eval/exec/compile/
    __import__ calls, but still rejects dunder and frame attributes."""
    # Arrange
    runtime_checked = (
        "import os\nfrom subprocess import run\nfrom . import x\n"
        "eval('1')\nexec('x')\ncompile('x', 's', 'exec')\n__import__('os')\n"
    )

    # Act & Assert: accepted statically in runtime mode...
    validate_code_security(runtime_checked, ["math"], check_imports=False)
    # ...but still rejected by the default (full) static check.
    with pytest.raises(SecurityError):
        validate_code_security(runtime_checked, ["math"])
    # Attribute escapes are rejected in both modes.
    for escape in ("().__class__.__bases__", "g.gi_frame.f_back"):
        with pytest.raises(SecurityError):
            validate_code_security(escape, ["math"], check_imports=False)


def test_safe_import_raises_an_import_security_error() -> None:
    """[FIX G2] A blocked import is both a SecurityError and an ImportError,
    so `except ImportError` in sandboxed code catches it."""
    # Arrange
    with tempfile.TemporaryDirectory() as tmp_dir:
        guard = BuiltinsGuard(
            file_system_guard=FileSystemGuard([tmp_dir]),
            authorized_imports=["math"],
        )
        safe_import = guard.build_builtins()["__import__"]

        # Act
        with pytest.raises(ImportSecurityError) as exc_info:
            safe_import("os")

        # Assert
        assert isinstance(exc_info.value, SecurityError)
        assert isinstance(exc_info.value, ImportError)
