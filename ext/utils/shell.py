# Copyright (C) 2020-present, Irene Adler 💜 (@Aluerie).
# Licensed under MPL-2.0, see the LICENSE file for details.
"""Running programs: with a timeout, their output captured, and without systemd's notify variables."""

from __future__ import annotations

import asyncio
import os
import time
from typing import cast

from .logs import prefixed_logger

log = prefixed_logger("🐚")

# Variables systemd gives this service for talking back to it; they're meant for the bot's own process only.
# A child that inherits them may notify systemd too, which logs "reception only permitted for main PID".
SYSTEMD_NOTIFY_VARIABLES = ("NOTIFY_SOCKET", "WATCHDOG_USEC", "WATCHDOG_PID")


class CommandFailedError(RuntimeError):
    """A program exited with a non-zero code; the message has the end of its output.

    A subclass of ``RuntimeError`` only so older ``except RuntimeError`` still catches it:
    catch it by name (or ``SHELL_ERRORS``), since asyncio and aiohttp raise plain ``RuntimeError`` for their bugs.
    """

    def __init__(self, args: tuple[str, ...], returncode: int, output: str) -> None:
        self.command = args
        self.returncode = returncode
        self.output = output
        # Only the program's name: the whole command line can be a long SQL query. The end of the output has the error.
        super().__init__(f"{args[0]} exited with code {returncode}: {output.strip()[-1500:]}")


# What running a program and checking its exit code can raise: it's missing, it timed out, or it failed.
SHELL_ERRORS = (OSError, TimeoutError, CommandFailedError)


def child_env() -> dict[str, str]:
    """Get this process's environment for a child process, minus the systemd notify variables."""
    return {key: value for key, value in os.environ.items() if key not in SYSTEMD_NOTIFY_VARIABLES}


# `timeout` is a parameter, not left to the caller's `asyncio.timeout`: cancelling would leave the process running.
async def run(*args: str, timeout: float = 60.0) -> tuple[int, str]:  # ruff: ignore[async-function-with-timeout]
    """Run a program and return its exit code together with its combined stdout and stderr.

    The process is killed and ``TimeoutError`` is raised if it takes longer than ``timeout`` seconds.
    """
    started = time.monotonic()
    process = await asyncio.create_subprocess_exec(
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        env=child_env(),
    )
    try:
        stdout, _ = await asyncio.wait_for(process.communicate(), timeout)
    except TimeoutError:
        process.kill()
        await process.wait()
        log.debug("{} timed out after {} s, killed", describe(args), timeout)
        raise
    # `communicate()` waits for the process to exit, so the return code is set by now.
    returncode = cast("int", process.returncode)
    log.debug("{} exited with code {} after {:.1f} s", describe(args), returncode, time.monotonic() - started)
    return returncode, stdout.decode(errors="replace")


async def run_checked(*args: str, timeout: float = 60.0) -> str:  # ruff: ignore[async-function-with-timeout]
    """Run a program like `run`, and return its output; raises ``CommandFailedError`` if it exits with non-zero."""
    returncode, output = await run(*args, timeout=timeout)
    if returncode != 0:
        raise CommandFailedError(args, returncode, output)
    return output


def describe(args: tuple[str, ...], limit: int = 200) -> str:
    """A command line for the log, on one line and cut short: `psql` gets whole SQL queries."""
    text = " ".join(" ".join(args).split())  # one line, runs of spaces squeezed
    return text if len(text) <= limit else text[: limit - 1] + "…"
