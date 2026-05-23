"""Unit test — FR-004 atomic isolated-venv recreation (spec 022 T007).

Re-syncing an isolated venv (``[asr]`` or ``[embed]``) must be atomic
from the caller's perspective:

  * The previous venv is preserved under ``<path>.prev`` until the new
    one is fully installed.
  * The final ``<path>`` is the freshly-installed venv.
  * If ``uv sync`` fails midway, the original ``<path>`` survives
    untouched so the operator can re-run from a known-good baseline.

Constitution I: this test is RED-first; the GREEN implementation lives
in ``services/isolated_venv.py`` (spec 022 T015/T016).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tube_scout.services import isolated_venv


@pytest.fixture
def patched_embed_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Path:
    """Redirect ``EMBED_VENV_PATH`` at a tmp directory so the test stays hermetic."""
    embed_dir = tmp_path / "venvs" / "embed"
    monkeypatch.setattr(isolated_venv, "EMBED_VENV_PATH", embed_dir)
    return embed_dir


def _fake_install_success(venv_path: Path, extra: str) -> None:
    """Pretend ``uv sync --extra <extra>`` finished — drop a marker file."""
    venv_path.mkdir(parents=True, exist_ok=True)
    (venv_path / "pyvenv.cfg").write_text(
        f"# fake {extra} venv\n", encoding="utf-8"
    )


def _fake_install_fail(_venv_path: Path, _extra: str) -> None:
    """Pretend ``uv sync`` raised ``RuntimeError`` mid-install."""
    raise RuntimeError("uv sync --extra embed failed (exit 1): network down")


def test_force_resync_preserves_previous_venv_as_dot_prev(
    monkeypatch: pytest.MonkeyPatch,
    patched_embed_path: Path,
) -> None:
    """FR-004 (a): ``ensure_embed_venv(force_resync=True)`` keeps the old venv as ``.prev``."""
    # Seed an existing "v0" venv that should end up renamed to .prev.
    patched_embed_path.mkdir(parents=True)
    (patched_embed_path / "pyvenv.cfg").write_text(
        "# v0\n", encoding="utf-8"
    )

    monkeypatch.setattr(
        isolated_venv, "_run_uv_sync", _fake_install_success
    )

    result = isolated_venv.ensure_embed_venv(force_resync=True)

    assert result == patched_embed_path
    prev_path = patched_embed_path.with_suffix(".prev")
    assert prev_path.exists(), (
        f"previous venv must be preserved at {prev_path}"
    )
    assert (prev_path / "pyvenv.cfg").read_text(encoding="utf-8") == "# v0\n"


def test_force_resync_swaps_in_new_venv_as_authority(
    monkeypatch: pytest.MonkeyPatch,
    patched_embed_path: Path,
) -> None:
    """FR-004 (b): after a successful resync, ``<path>`` is the new venv."""
    patched_embed_path.mkdir(parents=True)
    (patched_embed_path / "pyvenv.cfg").write_text(
        "# v0 (to be replaced)\n", encoding="utf-8"
    )

    def _install_new_marker(venv_path: Path, _extra: str) -> None:
        venv_path.mkdir(parents=True, exist_ok=True)
        (venv_path / "pyvenv.cfg").write_text(
            "# v1 (fresh)\n", encoding="utf-8"
        )

    monkeypatch.setattr(
        isolated_venv, "_run_uv_sync", _install_new_marker
    )

    isolated_venv.ensure_embed_venv(force_resync=True)

    final_marker = (patched_embed_path / "pyvenv.cfg").read_text(
        encoding="utf-8"
    )
    assert "v1 (fresh)" in final_marker, (
        f"<path> must be the new venv after swap; got {final_marker!r}"
    )


def test_force_resync_rolls_back_on_uv_sync_failure(
    monkeypatch: pytest.MonkeyPatch,
    patched_embed_path: Path,
) -> None:
    """FR-004 (c): if ``_run_uv_sync`` raises, original ``<path>`` survives untouched."""
    patched_embed_path.mkdir(parents=True)
    (patched_embed_path / "pyvenv.cfg").write_text(
        "# v0 (must survive)\n", encoding="utf-8"
    )

    monkeypatch.setattr(
        isolated_venv, "_run_uv_sync", _fake_install_fail
    )

    with pytest.raises(RuntimeError, match="uv sync"):
        isolated_venv.ensure_embed_venv(force_resync=True)

    surviving = (patched_embed_path / "pyvenv.cfg").read_text(
        encoding="utf-8"
    )
    assert "v0 (must survive)" in surviving, (
        "the original venv must survive on uv sync failure (rollback)"
    )
