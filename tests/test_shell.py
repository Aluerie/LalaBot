from __future__ import annotations

from ext.utils.shell import SHELL_ERRORS, CommandFailedError


def test_command_failed_keeps_the_end_of_the_output() -> None:
    error = CommandFailedError(("psql", "--command=select 1"), 2, "x" * 3000 + "the real error\n")
    assert str(error).startswith("psql exited with code 2: ")
    assert str(error).endswith("the real error")
    assert len(str(error)) < 1600
    assert error.returncode == 2


def test_shell_errors_skip_plain_runtime_errors() -> None:
    assert isinstance(CommandFailedError(("psql",), 1, ""), SHELL_ERRORS)
    assert not isinstance(RuntimeError("Session is closed"), SHELL_ERRORS)
