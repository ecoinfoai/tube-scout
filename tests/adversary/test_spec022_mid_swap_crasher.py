"""Adversary — MidSwapCrasher (spec 022 T015-T016 / FR-004).

Motivation
----------
``_atomic_resync`` runs in three phases:

  1. ``_run_uv_sync`` populates ``<venv_path>.new`` (cheap to discard).
  2. ``os.rename(<venv_path>, <venv_path>.prev)`` rotates the existing
     authoritative venv aside.
  3. ``os.rename(<venv_path>.new, <venv_path>)`` swaps the freshly-
     installed copy into place.

If the process crashes between phase 2 and phase 3 (e.g. SIGKILL from
an OOM-killer, kernel panic, power loss), the operator is left with
``<venv_path>.prev`` holding the only good copy. The contract for spec
022 says the prior venv is preserved at ``.prev`` so the operator can
recover manually — this adversary verifies that wording by injecting a
mid-rename ``OSError`` and asserting that ``.prev`` actually contains
the original tree.

The MORE pessimistic scenario (crash inside ``_run_uv_sync``) is already
covered by ``tests/unit/test_isolated_venv_atomic.py::
test_force_resync_rolls_back_on_uv_sync_failure``; this adversary tackles
the second rename — phase 3 — which the existing tests do NOT cover.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tube_scout.services import isolated_venv


@pytest.fixture
def patched_embed_path(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    embed_dir = tmp_path / "venvs" / "embed"
    monkeypatch.setattr(isolated_venv, "EMBED_VENV_PATH", embed_dir)
    monkeypatch.setattr(isolated_venv, "ASR_VENV_PATH", tmp_path / "venvs" / "asr")
    return embed_dir


def _fake_install_success(venv_path: Path, _extra: str) -> None:
    venv_path.mkdir(parents=True, exist_ok=True)
    (venv_path / "pyvenv.cfg").write_text("# fresh\n", encoding="utf-8")


def test_crash_between_dot_prev_rotate_and_new_swap_keeps_dot_prev(
    monkeypatch: pytest.MonkeyPatch,
    patched_embed_path: Path,
) -> None:
    """If the second ``os.rename`` (``.new`` → ``<path>``) fails, the original
    must still live at ``.prev`` so the operator can recover manually."""
    patched_embed_path.mkdir(parents=True)
    (patched_embed_path / "pyvenv.cfg").write_text("# v0\n", encoding="utf-8")
    monkeypatch.setattr(isolated_venv, "_run_uv_sync", _fake_install_success)

    real_rename = os.rename
    swap_calls: list[tuple[str, str]] = []

    def crashing_rename(src, dst):  # noqa: ANN001 — narrow shim
        swap_calls.append((str(src), str(dst)))
        # Allow the first rename (venv_path → .prev). Crash on the second
        # rename (.new → venv_path).
        if str(dst).endswith(str(patched_embed_path)):
            raise OSError("simulated mid-swap SIGKILL — disk full")
        return real_rename(src, dst)

    monkeypatch.setattr("tube_scout.services.isolated_venv.os.rename", crashing_rename)

    with pytest.raises(OSError, match="simulated mid-swap"):
        isolated_venv.ensure_embed_venv(force_resync=True)

    prev_path = patched_embed_path.with_suffix(".prev")
    assert prev_path.exists(), (
        f"after a mid-swap crash, the original venv must still be at {prev_path} "
        f"for operator-side rollback"
    )
    assert (prev_path / "pyvenv.cfg").read_text(encoding="utf-8") == "# v0\n", (
        ".prev must hold the v0 tree byte-identical"
    )
    # The .new tree may still be on disk (its rename failed); fine — the
    # operator can move it manually. The CRITICAL invariant is that the
    # only good copy is recoverable.


def test_pre_existing_dot_prev_pollution_is_replaced_on_resync(
    monkeypatch: pytest.MonkeyPatch,
    patched_embed_path: Path,
) -> None:
    """A leftover ``.prev`` from a previous failed run must not block a fresh resync.

    The implementation removes any pre-existing ``.prev`` *before* the
    rotate so a successful resync never accumulates two generations of
    backups. If a refactor accidentally swaps these two lines (rotate
    before clearing ``.prev``), the existing ``.prev`` would survive and
    the operator would silently lose the prior generation.
    """
    patched_embed_path.mkdir(parents=True)
    (patched_embed_path / "pyvenv.cfg").write_text(
        "# new generation\n", encoding="utf-8"
    )
    # Plant a stale .prev from a hypothetical previous resync.
    stale_prev = patched_embed_path.with_suffix(".prev")
    stale_prev.mkdir(parents=True)
    (stale_prev / "pyvenv.cfg").write_text("# STALE\n", encoding="utf-8")
    (stale_prev / "stale_marker").write_text("evict me", encoding="utf-8")

    monkeypatch.setattr(isolated_venv, "_run_uv_sync", _fake_install_success)

    isolated_venv.ensure_embed_venv(force_resync=True)

    # The new ``.prev`` should be the "new generation" tree from before
    # the resync — NOT the stale "# STALE\n" marker.
    assert stale_prev.exists()
    assert (stale_prev / "pyvenv.cfg").read_text(encoding="utf-8") == "# new generation\n", (
        ".prev should hold the previous-but-just-replaced venv, "
        "not a stale older generation"
    )
    assert not (stale_prev / "stale_marker").exists(), (
        "stale .prev contents must be wiped before the rotation"
    )


def test_leftover_dot_new_from_prior_failed_run_is_cleared(
    monkeypatch: pytest.MonkeyPatch,
    patched_embed_path: Path,
) -> None:
    """A leftover ``.new`` from a previous failed install must be wiped before retry.

    ``_atomic_resync`` documents: 'Clear any leftover from a prior failed
    attempt.' This adversary plants a sentinel inside ``.new`` and
    asserts it is gone after the next force_resync succeeds.
    """
    patched_embed_path.mkdir(parents=True)
    (patched_embed_path / "pyvenv.cfg").write_text("# v0\n", encoding="utf-8")
    stale_new = patched_embed_path.with_suffix(patched_embed_path.suffix + ".new")
    stale_new.mkdir(parents=True)
    (stale_new / "stale_sentinel").write_text("from previous failure", encoding="utf-8")

    monkeypatch.setattr(isolated_venv, "_run_uv_sync", _fake_install_success)

    isolated_venv.ensure_embed_venv(force_resync=True)

    # After a successful resync the .new is renamed away; the path no
    # longer exists.
    assert not stale_new.exists(), (
        ".new should be consumed by the rename — leftover from prior failure "
        "must not contaminate the swap"
    )
    # The contents of the new <path> should NOT carry the stale sentinel —
    # otherwise the prior run's partial install leaked through.
    assert not (patched_embed_path / "stale_sentinel").exists()
