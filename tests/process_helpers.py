"""Wait for events of synthetic child processes instead of sleeping for a fixed time."""

from __future__ import annotations

import contextlib
import os
import signal
import time
from pathlib import Path

import pytest

# Ends a broken run only: no assertion depends on how fast an awaited event arrives.
HANG_GUARD_SECONDS = 30.0
# Outlives the guard, so a child that is gone was stopped and did not simply finish.
CHILD_SECONDS = 60


def wait_for_pid(path: Path) -> int:
    """Wait until a child has published its process ID in ``path``."""
    deadline = time.monotonic() + HANG_GUARD_SECONDS
    while not (path.exists() and path.stat().st_size):
        if time.monotonic() >= deadline:
            pytest.fail(f"synthetic child did not publish {path.name}")
        time.sleep(0.01)
    return int(path.read_text())


def assert_process_gone(pid: int) -> None:
    """Wait until ``pid`` no longer exists (POSIX only); fail if it survives."""
    deadline = time.monotonic() + HANG_GUARD_SECONDS
    while True:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        if time.monotonic() >= deadline:
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)
            pytest.fail(f"synthetic child {pid} survived cleanup")
        time.sleep(0.01)
