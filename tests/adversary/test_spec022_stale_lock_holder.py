"""Adversary — StaleLockHolder + WrongPidVenvLockFile (spec 022 T015 / FR-004).

Motivation
----------
``services/isolated_venv.py::_venv_lock`` writes a per-venv lockfile at
``~/.cache/tube-scout/venvs/.lock-{name}``. The implementation comment
says "the file itself stays on disk between runs because removing it
would race with a concurrent acquirer". That is correct, BUT it also
means a *crashed* prior holder leaves the file behind — fcntl.flock
clears the kernel-side lock automatically when the holder's fd closes
(including on process death), so a stale on-disk file should NOT block
a new acquirer.

Two adversary scenarios:

  1. ``.lock-embed`` exists on disk before any acquirer runs (simulating
     a previous process that crashed mid-install). The new acquirer must
     return promptly (≤ 2 sec) — flock is fd-scoped, not file-scoped.
  2. ``.lock-embed`` contains corrupted content (non-numeric, negative,
     or a giant PID-ish blob from an old design). The new acquirer
     must still succeed — the spec 022 implementation does NOT track
     PIDs (it relies entirely on flock semantics), so any content is
     legal.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from tube_scout.services import isolated_venv


@pytest.fixture
def patched_paths(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    cache_root = tmp_path / "venvs"
    monkeypatch.setattr(isolated_venv, "ASR_VENV_PATH", cache_root / "asr")
    monkeypatch.setattr(isolated_venv, "EMBED_VENV_PATH", cache_root / "embed")
    return cache_root


def test_stale_lockfile_from_crashed_prior_run_does_not_block(
    patched_paths: Path,
) -> None:
    """A leftover ``.lock-embed`` from a crashed prior run must not hang the new caller."""
    patched_paths.mkdir(parents=True, exist_ok=True)
    stale_lock = patched_paths / ".lock-embed"
    stale_lock.write_text("", encoding="utf-8")
    assert stale_lock.exists()

    t0 = time.monotonic()
    with isolated_venv._venv_lock("embed"):
        elapsed = time.monotonic() - t0
    # Should be effectively instant; we give 2 sec headroom for slow CI.
    assert elapsed < 2.0, (
        f"acquiring a stale lockfile from a crashed prior run took {elapsed}s; "
        "fcntl.flock should release automatically on prior fd close"
    )


def test_lockfile_with_corrupted_non_numeric_content_is_acceptable(
    patched_paths: Path,
) -> None:
    """The spec 022 lock relies on flock, not on file content. A garbage
    payload from an older design should not break acquisition."""
    patched_paths.mkdir(parents=True, exist_ok=True)
    (patched_paths / ".lock-embed").write_text(
        "NOT_A_PID:" + ("x" * 1024), encoding="utf-8"
    )
    with isolated_venv._venv_lock("embed"):
        pass  # Just acquiring + releasing is the assertion.


def test_lockfile_with_negative_pid_blob_is_acceptable(
    patched_paths: Path,
) -> None:
    """Negative integers in the lockfile must not be interpreted as a PID."""
    patched_paths.mkdir(parents=True, exist_ok=True)
    (patched_paths / ".lock-embed").write_text("-99999\n", encoding="utf-8")
    with isolated_venv._venv_lock("embed"):
        pass


def test_lockfile_remains_after_release(patched_paths: Path) -> None:
    """The lockfile must persist between runs by design (avoids race on
    file removal). Verifies the in-code comment."""
    patched_paths.mkdir(parents=True, exist_ok=True)
    with isolated_venv._venv_lock("embed"):
        pass
    lock_path = patched_paths / ".lock-embed"
    assert lock_path.exists(), (
        "lock file must persist on disk between runs (per implementation comment)"
    )
