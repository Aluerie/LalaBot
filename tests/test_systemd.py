from __future__ import annotations

import asyncio
import os
import signal
import sys
import time

import pytest

from ext.utils.systemd import monotonic_to_unix, run_until_sigterm


def test_zero_means_never() -> None:
    assert monotonic_to_unix("0") is None


def test_not_a_number() -> None:
    assert monotonic_to_unix("") is None


def test_now() -> None:
    now_usec = str(int(time.monotonic() * 1_000_000))
    unix = monotonic_to_unix(now_usec)
    assert unix is not None
    assert abs(unix - time.time()) <= 1


@pytest.mark.skipif(sys.platform == "win32", reason="no SIGTERM handlers on Windows")
def test_sigterm_cleans_up_and_exits_normally() -> None:
    cleaned_up: list[bool] = []

    async def bot() -> None:
        try:
            os.kill(os.getpid(), signal.SIGTERM)
            await asyncio.sleep(10)
        finally:
            cleaned_up.append(True)

    asyncio.run(run_until_sigterm(bot()))  # returns instead of dying or raising
    assert cleaned_up == [True]


def test_finishing_without_sigterm() -> None:
    async def bot() -> None:
        await asyncio.sleep(0)

    asyncio.run(run_until_sigterm(bot()))
