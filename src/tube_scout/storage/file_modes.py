"""Restrictive file-mode helper for files holding PII / evaluation data.

2026-06-13 privacy audit (C-1): SQLite databases, embeddings Parquet,
HTML/XLSX/CSV reports and migration backups carry professor names,
transcripts and suspicion scores, but were created with umask-default
permissions (usually 0o644) — readable by other accounts on a shared
host. Every site that creates one of those files calls
:func:`restrict_file_mode` right after the write so the on-disk mode is
0o600 regardless of the operator's umask.

SQLite note: WAL/SHM sidecar files inherit the main database file's
permissions, so restricting the ``.db`` file at creation covers them.

JSON stores already use ``mkstemp`` (0o600 by default) and are not
routed through this helper. See ``docs/data-retention-policy.md``.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

SENSITIVE_FILE_MODE = 0o600

_logger = logging.getLogger(__name__)


def restrict_file_mode(path: Path) -> None:
    """Chmod ``path`` to 0o600, warning instead of raising on failure.

    Failure is non-fatal (tmpfs / CI bind-mounts / non-POSIX runners can
    reject chmod) but is always surfaced as a WARNING so the operator
    knows the restrictive-permission expectation did not take effect.

    Args:
        path: File that holds PII or evaluation data. A missing file is
            ignored (e.g. a caller that conditionally skipped the write).
    """
    try:
        os.chmod(path, SENSITIVE_FILE_MODE)
    except FileNotFoundError:
        return
    except OSError as exc:
        _logger.warning(
            "Could not chmod %s to 0600 (%s); the file holds PII or "
            "evaluation data — verify it is not readable by other users.",
            path,
            exc,
        )
