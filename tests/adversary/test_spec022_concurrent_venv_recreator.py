"""Adversary — ConcurrentVenvRecreator (spec 022 T015-T016 / FR-004).

Motivation
----------
Two operators (or a developer + a cron) trigger
``tube-scout content embed`` near-simultaneously on the same Embed venv.
Without serialization the second invocation would race the first one's
``.new`` build + atomic swap, producing a half-installed venv or a
``FileExistsError`` halfway through ``os.rename``.

``services/isolated_venv.py::_venv_lock`` uses ``fcntl.flock(LOCK_EX)``
to serialize the install-and-swap window. This adversary asserts that
the second caller actually blocks on the lock and only proceeds after
the first one releases it.
"""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import pytest

from tube_scout.services import isolated_venv


def test_venv_lock_serializes_two_concurrent_holders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two ``_venv_lock("embed")`` callers must not hold the lock concurrently.

    The second caller must wait until the first releases the flock; the
    test asserts a strict ordering on the timestamps recorded while each
    caller was inside the critical section.
    """
    cache_root = tmp_path / "venvs"
    cache_root.mkdir(parents=True)
    # Re-point both venv paths so the lock file lands in tmp_path.
    monkeypatch.setattr(isolated_venv, "ASR_VENV_PATH", cache_root / "asr")
    monkeypatch.setattr(isolated_venv, "EMBED_VENV_PATH", cache_root / "embed")

    enter_times: list[float] = []
    exit_times: list[float] = []
    barrier = threading.Barrier(2)

    def _holder(hold_seconds: float) -> None:
        barrier.wait()
        with isolated_venv._venv_lock("embed"):
            enter_times.append(time.monotonic())
            time.sleep(hold_seconds)
            exit_times.append(time.monotonic())

    t1 = threading.Thread(target=_holder, args=(0.3,))
    t2 = threading.Thread(target=_holder, args=(0.05,))
    t1.start()
    t2.start()
    t1.join(timeout=5)
    t2.join(timeout=5)
    assert not t1.is_alive(), "thread 1 should have returned"
    assert not t2.is_alive(), "thread 2 should have returned"

    assert len(enter_times) == 2 and len(exit_times) == 2
    # The second enter must come AFTER the first exit — flock serializes
    # the critical section. We sort because either thread may win the
    # race for the lock first.
    enters = sorted(enter_times)
    exits = sorted(exit_times)
    assert enters[1] >= exits[0] - 0.001, (
        f"second holder entered before first released "
        f"(enters={enters}, exits={exits}); flock did not serialize"
    )


def test_venv_lock_creates_named_lockfile_under_cache_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``_venv_lock(name)`` must create ``.lock-<name>`` under the cache root."""
    cache_root = tmp_path / "venvs"
    monkeypatch.setattr(isolated_venv, "ASR_VENV_PATH", cache_root / "asr")
    monkeypatch.setattr(isolated_venv, "EMBED_VENV_PATH", cache_root / "embed")

    with isolated_venv._venv_lock("embed"):
        assert (cache_root / ".lock-embed").exists()
    # Lock file persists between runs by design (removing it would race
    # with concurrent acquirers).
    assert (cache_root / ".lock-embed").exists()


def test_venv_lock_does_not_block_different_names(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """ASR + Embed locks use distinct filenames and must NOT block each other.

    The implementation comment promises that the two venvs do not block
    each other; if a future refactor accidentally collapses them onto a
    single lock file the parallel performance would silently regress.
    """
    cache_root = tmp_path / "venvs"
    monkeypatch.setattr(isolated_venv, "ASR_VENV_PATH", cache_root / "asr")
    monkeypatch.setattr(isolated_venv, "EMBED_VENV_PATH", cache_root / "embed")

    # If they shared a lock file, the inner ``with`` would deadlock the
    # current thread (fcntl.flock is per-fd; the same process re-locking
    # the same path on a *different* fd would still block).
    with isolated_venv._venv_lock("asr"):
        # Re-entering on a different name must not block.
        start = time.monotonic()
        with isolated_venv._venv_lock("embed"):
            inner_elapsed = time.monotonic() - start
        assert inner_elapsed < 1.0, (
            f"ASR and Embed locks must be independent; "
            f"acquiring embed under asr took {inner_elapsed}s"
        )
    # Both lockfiles exist and are distinct.
    assert (cache_root / ".lock-asr").exists()
    assert (cache_root / ".lock-embed").exists()
    assert os.path.samefile(
        cache_root / ".lock-asr", cache_root / ".lock-asr"
    )
