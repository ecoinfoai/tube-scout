"""T063 RED — Spec 024 Phase 7 / FR-035: isolated venv directory check.

Spec 022 §5 carry-over #5 — ``ensure_embed_venv`` short-circuits with
``path.exists() and not force_resync`` but ``path.exists()`` returns
``True`` for ANY filesystem entry at that location, including a regular
file. If an operator's tmpdir cleanup script (or a stray test) drops a
non-directory at ``~/.cache/tube-scout/venvs/embed`` the helper happily
returns the path and the wrapper subprocess then fails opaquely on
``<venv>/bin/python`` not being found.

Spec 024 FR-035 adds an ``is_dir()`` boundary so the helper fails fast
with a clear English error message ahead of the subprocess invocation.
"""

from __future__ import annotations

from pathlib import Path

import pytest


def test_ensure_embed_venv_rejects_regular_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A regular file at the venv path must raise, not silently succeed."""
    from tube_scout.services import isolated_venv

    fake_path = tmp_path / "embed-as-file"
    fake_path.write_text("not a venv\n", encoding="utf-8")

    monkeypatch.setattr(isolated_venv, "EMBED_VENV_PATH", fake_path)

    with pytest.raises(RuntimeError) as exc_info:
        isolated_venv.ensure_embed_venv()

    # Boundary message must surface the path so the operator can act
    # without re-tracing the failure.
    assert str(fake_path) in str(exc_info.value), exc_info.value
