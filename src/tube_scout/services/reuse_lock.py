"""Department-scoped file lock for spec 019 reuse analyze (research.md §9).

The reuse analyze pipeline must be single-writer per department to avoid
clobbering the SQLite ``reuse_runs`` / ``reuse_checkpoints`` tables and
to keep checkpoint files consistent. We implement this with a POSIX
advisory lock (``fcntl.flock`` with ``LOCK_EX | LOCK_NB``) on a lock
file located under ``$XDG_CACHE_HOME/tube-scout/reuse-locks/<alias>.lock``.

The lock file body holds the ``run_id`` of the currently-running
analysis so that a concurrent caller can surface the existing run_id
back to the operator (FR-021).
"""

from __future__ import annotations

import errno
import fcntl
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

__all__ = ["ConcurrentRunError", "acquire_department_lock"]


class ConcurrentRunError(RuntimeError):
    """Raised when another reuse analyze is already running for a department.

    The user-facing surface (CLI) must translate this to a non-zero exit
    code while echoing ``existing_run_id`` so the operator can identify
    or kill the in-progress run.

    Attributes:
        existing_run_id: The run_id of the in-progress analysis as read
            from the lock file body. Empty string if the lock file was
            held but empty (e.g. the holder crashed between flock and
            write).
        alias: The department alias the caller attempted to lock.
    """

    def __init__(self, existing_run_id: str, alias: str) -> None:
        self.existing_run_id = existing_run_id
        self.alias = alias
        super().__init__(
            f"Another reuse analyze is running for department '{alias}' "
            f"(run_id={existing_run_id})"
        )


def _lock_dir() -> Path:
    """Resolve the lock directory honoring XDG_CACHE_HOME (research.md §9).

    Returns:
        Path to ``$XDG_CACHE_HOME/tube-scout/reuse-locks`` if the env var
        is set; otherwise ``~/.cache/tube-scout/reuse-locks``.
    """
    xdg = os.environ.get("XDG_CACHE_HOME")
    base = Path(xdg) if xdg else Path.home() / ".cache"
    return base / "tube-scout" / "reuse-locks"


def _read_lock_body(lock_path: Path) -> str:
    """Read the lock file body (the holding run_id).

    Args:
        lock_path: Path to the per-department lock file.

    Returns:
        The decoded, stripped lock body, or an empty string if the file
        cannot be read (e.g. it was unlinked between flock failure and
        the read).
    """
    try:
        return lock_path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


@contextmanager
def acquire_department_lock(alias: str, run_id: str) -> Iterator[None]:
    """Acquire an exclusive non-blocking file lock for a department.

    The lock file lives at ``$XDG_CACHE_HOME/tube-scout/reuse-locks/<alias>.lock``
    (falling back to ``~/.cache/...``). The kernel-level POSIX advisory
    lock is obtained via ``fcntl.flock(LOCK_EX | LOCK_NB)``; the file
    body is then truncated and re-written with ``run_id`` so that any
    contending acquirer can read out the active run.

    Args:
        alias: Department alias used as the lock filename stem.
        run_id: UUID v4 string of the current analysis run, written to
            the lock file body for diagnostics.

    Yields:
        ``None`` while the lock is held.

    Raises:
        ConcurrentRunError: Another process already holds the lock for
            this alias. Carries the existing run_id read from the lock
            file body and the alias.

    Notes:
        The kernel-level flock is per-file-description and is released
        automatically when ``fd`` is closed. We additionally truncate
        the body on release so a subsequent acquirer reads only its own
        run_id, never a stale one. We do not unlink the lock file —
        leaving the inode in place keeps subsequent acquires cheap and
        avoids the unlink/recreate race documented in research.md §9.
    """
    lock_dir = _lock_dir()
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_path = lock_dir / f"{alias}.lock"

    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            if exc.errno not in (errno.EAGAIN, errno.EACCES):
                raise
            existing = _read_lock_body(lock_path)
            raise ConcurrentRunError(existing, alias) from None

        os.lseek(fd, 0, os.SEEK_SET)
        os.ftruncate(fd, 0)
        os.write(fd, run_id.encode("utf-8"))
        os.fsync(fd)

        try:
            yield
        finally:
            try:
                os.lseek(fd, 0, os.SEEK_SET)
                os.ftruncate(fd, 0)
                os.fsync(fd)
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)
