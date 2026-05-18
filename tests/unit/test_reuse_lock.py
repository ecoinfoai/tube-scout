"""Unit tests for reuse_lock service (T018 RED).

Per spec 019 research.md section 9, the file lock primitive uses
``fcntl.flock`` with ``LOCK_EX | LOCK_NB`` against a department-scoped
lock file at ``~/.cache/tube-scout/reuse-locks/<alias>.lock``. The lock
file body stores the in-progress ``run_id`` so that a second concurrent
attempt can surface it back to the operator.

These tests are written before the implementation exists (T019). They
must fail at import time with ``ModuleNotFoundError`` until
``tube_scout.services.reuse_lock`` lands.
"""

from __future__ import annotations

import fcntl
import os
from pathlib import Path

import pytest

from tube_scout.services.reuse_lock import (
    ConcurrentRunError,
    acquire_department_lock,
)


@pytest.fixture
def lock_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Redirect XDG_CACHE_HOME so the lock directory is sandboxed.

    The implementation is expected to honor ``XDG_CACHE_HOME`` and place
    department locks under ``$XDG_CACHE_HOME/tube-scout/reuse-locks/``.

    Args:
        tmp_path: Pytest-provided temporary directory.
        monkeypatch: Pytest monkeypatch fixture for env mutation.

    Returns:
        The expected lock directory under the sandboxed cache root.
    """
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    return tmp_path / "tube-scout" / "reuse-locks"


def test_acquire_lock_on_free_path(lock_dir: Path) -> None:
    """A fresh alias should acquire the lock and persist the run_id."""
    alias = "computer-science"
    run_id = "11111111-1111-4111-8111-111111111111"

    with acquire_department_lock(alias, run_id):
        lock_file = lock_dir / f"{alias}.lock"
        assert lock_file.exists(), "lock file must be created on acquire"
        body = lock_file.read_text(encoding="utf-8").strip()
        assert body == run_id, (
            f"lock file body must contain the active run_id; got {body!r}"
        )


def test_acquire_releases_on_context_exit(lock_dir: Path) -> None:
    """After the context exits, a fresh acquire on the same alias succeeds."""
    alias = "nursing"
    first_run_id = "22222222-2222-4222-8222-222222222222"
    second_run_id = "33333333-3333-4333-8333-333333333333"

    with acquire_department_lock(alias, first_run_id):
        pass

    # Second acquire must succeed because the first context released.
    with acquire_department_lock(alias, second_run_id):
        lock_file = lock_dir / f"{alias}.lock"
        body = lock_file.read_text(encoding="utf-8").strip()
        assert body == second_run_id, (
            "second acquire must overwrite the lock body with its own run_id"
        )


def test_concurrent_acquire_raises_with_existing_run_id(lock_dir: Path) -> None:
    """A second acquire while the lock is held raises ConcurrentRunError.

    The exception must carry the run_id that the first holder wrote to
    the lock file body, so the operator can identify the active run.
    """
    alias = "dental-hygiene"
    first_run_id = "44444444-4444-4444-8444-444444444444"
    second_run_id = "55555555-5555-4555-8555-555555555555"

    with acquire_department_lock(alias, first_run_id):
        with pytest.raises(ConcurrentRunError) as excinfo:
            with acquire_department_lock(alias, second_run_id):
                pytest.fail(
                    "second acquire must not enter the context while held"
                )

        err = excinfo.value
        assert err.existing_run_id == first_run_id, (
            "ConcurrentRunError must expose the run_id read from the lock body"
        )
        assert err.alias == alias, (
            "ConcurrentRunError must expose the department alias"
        )


def test_lock_file_created_in_xdg_cache_subdir(lock_dir: Path) -> None:
    """The lock file path must match the documented XDG layout."""
    alias = "radiology"
    run_id = "66666666-6666-4666-8666-666666666666"

    with acquire_department_lock(alias, run_id):
        expected = lock_dir / f"{alias}.lock"
        assert expected.exists(), (
            f"lock file expected at {expected!s}, but it was not created"
        )
        assert expected.parent == lock_dir, (
            "lock file must live directly under "
            "$XDG_CACHE_HOME/tube-scout/reuse-locks/"
        )


def test_flock_is_non_blocking_eagain(lock_dir: Path) -> None:
    """Holding the lock blocks an independent fcntl.flock(LOCK_EX|LOCK_NB).

    This is the low-level guarantee that ConcurrentRunError rides on:
    once the context manager owns the file, any other file-descriptor
    pointing at the same path must immediately receive EAGAIN.
    """
    alias = "physical-therapy"
    run_id = "77777777-7777-4777-8777-777777777777"

    with acquire_department_lock(alias, run_id):
        lock_file = lock_dir / f"{alias}.lock"
        fd = os.open(str(lock_file), os.O_RDWR)
        try:
            with pytest.raises(BlockingIOError) as excinfo:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            assert excinfo.value.errno in (
                11,  # EAGAIN on Linux
                35,  # EAGAIN on some BSDs (defensive — Linux is canonical here)
            ), f"expected EAGAIN, got errno={excinfo.value.errno}"
        finally:
            os.close(fd)
