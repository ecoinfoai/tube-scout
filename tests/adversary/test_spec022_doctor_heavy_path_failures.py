"""Adversary — DoctorHeavyPathTimeout + DoctorAsrVenvAbsent (spec 022 T019-T021 / FR-001 + SC-002).

Motivation
----------
``cli/doctor.py::_check_asr_venv_heavy`` and ``_check_embed_venv_heavy``
spawn a subprocess inside the isolated venv to actually load the ML
model (``WhisperModel('tiny')`` / ``SentenceTransformer('all-MiniLM-
L6-v2')``). The subprocess is bounded by ``timeout=10`` seconds.

Three adversary surfaces:

  1. The subprocess **hangs past 10 seconds** — must produce a FAIL row
     with the explicit "model load timeout (>10s)" wording + recovery
     command, not crash the whole doctor.
  2. The venv path **does not exist** at all — must return FAIL with
     ``absent at <path>`` + ``uv sync --extra {asr,embed} --force-resync``
     hint, not raise ``FileNotFoundError`` upward.
  3. The subprocess raises a low-level ``OSError`` (e.g. ``[Errno 13]
     Permission denied`` because someone chmod'd ``bin/python`` to
     ``000``) — must surface FAIL with the OS-error string in the hint,
     not crash.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest


class _FakeSubprocess:
    """Minimal stand-in for the ``subprocess`` module."""

    def __init__(self, fake_run):  # noqa: ANN001 — narrow internal shim
        self._fake_run = fake_run

    def run(self, *args, **kwargs):  # noqa: ANN001, ANN003
        return self._fake_run(*args, **kwargs)

    def __getattr__(self, name: str):
        return getattr(subprocess, name)


def test_embed_heavy_path_subprocess_hang_surfaces_timeout_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hung subprocess (TimeoutExpired) must produce a FAIL row with
    explicit timeout wording, not crash."""
    from tube_scout.cli import doctor as doctor_mod
    from tube_scout.cli.doctor import _FAIL

    embed_venv = tmp_path / "embed"
    (embed_venv / "bin").mkdir(parents=True)
    (embed_venv / "bin" / "python").touch()
    monkeypatch.setattr(
        "tube_scout.services.isolated_venv.EMBED_VENV_PATH", embed_venv
    )

    def hanging_run(cmd, **kwargs):  # noqa: ANN001
        # subprocess.TimeoutExpired is the canonical way to model a
        # subprocess that exceeded its timeout window.
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=kwargs.get("timeout", 10))

    monkeypatch.setattr(doctor_mod, "subprocess", _FakeSubprocess(hanging_run))

    r = doctor_mod._check_embed_venv_heavy()
    assert r.status == _FAIL, r
    detail_lower = r.detail.lower()
    assert "timeout" in detail_lower, (
        f"timeout FAIL must surface the word 'timeout'; got {r.detail!r}"
    )
    assert ">10s" in r.detail or "10s" in r.detail, (
        f"timeout FAIL must surface the budget; got {r.detail!r}"
    )
    assert "tube-scout doctor --sync-isolated-venvs" in detail_lower, (
        f"timeout FAIL must include the authoritative recovery command; "
        f"got {r.detail!r}"
    )


def test_asr_heavy_path_subprocess_hang_surfaces_timeout_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Same scenario as embed but on the ASR probe — symmetry guard."""
    from tube_scout.cli import doctor as doctor_mod
    from tube_scout.cli.doctor import _FAIL

    asr_venv = tmp_path / "asr"
    (asr_venv / "bin").mkdir(parents=True)
    (asr_venv / "bin" / "python").touch()
    monkeypatch.setattr(
        "tube_scout.services.isolated_venv.ASR_VENV_PATH", asr_venv
    )

    def hanging_run(cmd, **kwargs):  # noqa: ANN001
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=kwargs.get("timeout", 10))

    monkeypatch.setattr(doctor_mod, "subprocess", _FakeSubprocess(hanging_run))

    r = doctor_mod._check_asr_venv_heavy()
    assert r.status == _FAIL, r
    assert "timeout" in r.detail.lower(), r.detail
    # Recovery wording: authoritative entry point (the earlier
    # `uv sync --extra asr --force-resync` was a documented operator
    # onboarding bug — replaced 2026-05-24).
    assert "tube-scout doctor --sync-isolated-venvs" in r.detail, r.detail


def test_embed_heavy_path_when_venv_absent_returns_fail_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When the venv directory does not exist, the probe must short-
    circuit with FAIL + the ``absent at <path>`` hint."""
    from tube_scout.cli.doctor import _FAIL, _check_embed_venv_heavy

    absent_path = tmp_path / "no-such-venv"
    monkeypatch.setattr(
        "tube_scout.services.isolated_venv.EMBED_VENV_PATH", absent_path
    )

    r = _check_embed_venv_heavy()
    assert r.status == _FAIL, r
    assert "absent" in r.detail.lower(), (
        f"missing venv FAIL must say 'absent'; got {r.detail!r}"
    )
    assert str(absent_path) in r.detail, (
        f"FAIL detail should include the venv path so the operator can "
        f"grep their logs; got {r.detail!r}"
    )
    assert "tube-scout doctor --sync-isolated-venvs" in r.detail, (
        f"recovery wording must reference the authoritative entry point "
        f"(operator onboarding bug surfaced 2026-05-24 — the earlier "
        f"`uv sync --extra embed --force-resync` wording was wrong); "
        f"got {r.detail!r}"
    )


def test_asr_heavy_path_when_venv_absent_returns_fail_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ASR symmetry — the venv-absent path must also FAIL gracefully."""
    from tube_scout.cli.doctor import _FAIL, _check_asr_venv_heavy

    absent_path = tmp_path / "no-such-venv"
    monkeypatch.setattr(
        "tube_scout.services.isolated_venv.ASR_VENV_PATH", absent_path
    )

    r = _check_asr_venv_heavy()
    assert r.status == _FAIL, r
    assert "absent" in r.detail.lower()
    assert "tube-scout doctor --sync-isolated-venvs" in r.detail


def test_embed_heavy_path_oserror_during_subprocess_surfaces_fail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A low-level OSError (Permission denied, ENOENT during exec, etc.)
    must produce FAIL with the OS error in the hint — not a crash."""
    from tube_scout.cli import doctor as doctor_mod
    from tube_scout.cli.doctor import _FAIL

    embed_venv = tmp_path / "embed"
    (embed_venv / "bin").mkdir(parents=True)
    (embed_venv / "bin" / "python").touch()
    monkeypatch.setattr(
        "tube_scout.services.isolated_venv.EMBED_VENV_PATH", embed_venv
    )

    def osfail_run(cmd, **kwargs):  # noqa: ANN001
        raise OSError(13, "Permission denied")

    monkeypatch.setattr(doctor_mod, "subprocess", _FakeSubprocess(osfail_run))

    r = doctor_mod._check_embed_venv_heavy()
    assert r.status == _FAIL, r
    # OSError stringification + recovery wording.
    detail_lower = r.detail.lower()
    assert "permission denied" in detail_lower or "errno" in detail_lower, (
        f"OSError FAIL must surface the underlying message; got {r.detail!r}"
    )
    assert "tube-scout doctor --sync-isolated-venvs" in detail_lower
