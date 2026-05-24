"""T056 RED — Spec 024 Phase 7 / FR-034 / SC-016: doctor probe expansion.

Spec 020 added a single-module probe for ``torch`` in the main ``.venv``
(``_check_main_venv_leak``). Spec 024 expands it to three modules so the
constitution invariant §5 (main ``.venv`` lean) is enforced for every
heavy-ML dependency we isolate:

- ``torch``
- ``faster_whisper``
- ``sentence_transformers``

The probe must fail loudly when ANY of the three becomes importable and
the failure detail must contain the byte-stable recovery command
``rm -rf .venv && uv sync``. The contract is documented in
``specs/024-reuse-enrichment-cleanup/contracts/doctor_probe_extension.md``.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable

import pytest


class _FakeSubprocess:
    """Minimal stand-in that intercepts the doctor module's
    ``subprocess.run`` calls so the probe behavior is deterministic."""

    def __init__(self, run_impl: Callable[..., subprocess.CompletedProcess]) -> None:
        self.run = run_impl  # type: ignore[assignment]
        # Re-export the typed sentinel exceptions the real module uses
        # so monkeypatched code paths that reference them still work.
        self.TimeoutExpired = subprocess.TimeoutExpired
        self.CompletedProcess = subprocess.CompletedProcess


def _make_run(
    importable: set[str],
) -> Callable[..., subprocess.CompletedProcess]:
    """Build a fake ``run`` that returns exit 0 only for modules in
    ``importable`` and 1 otherwise."""

    def _run(cmd, **kwargs):  # type: ignore[no-untyped-def]
        joined = " ".join(cmd)
        for module in importable:
            if module in joined:
                return subprocess.CompletedProcess(
                    cmd, 0, stdout="", stderr=""
                )
        return subprocess.CompletedProcess(
            cmd,
            1,
            stdout="",
            stderr="ModuleNotFoundError",
        )

    return _run


def test_probe_detects_three_modules(monkeypatch: pytest.MonkeyPatch) -> None:
    """Probe must iterate over torch, faster_whisper, sentence_transformers."""
    from tube_scout.cli import doctor as doctor_mod

    seen: list[str] = []

    def fake_run(cmd, **kwargs):  # type: ignore[no-untyped-def]
        joined = " ".join(cmd)
        for module in ("torch", "faster_whisper", "sentence_transformers"):
            if module in joined:
                seen.append(module)
                break
        return subprocess.CompletedProcess(
            cmd, 1, stdout="", stderr="ModuleNotFoundError"
        )

    monkeypatch.setattr(doctor_mod, "subprocess", _FakeSubprocess(fake_run))
    doctor_mod._check_main_venv_leak()

    assert set(seen) == {"torch", "faster_whisper", "sentence_transformers"}, seen


def test_probe_passes_when_lean(monkeypatch: pytest.MonkeyPatch) -> None:
    """All three imports fail → probe is PASS."""
    from tube_scout.cli import doctor as doctor_mod
    from tube_scout.cli.doctor import _PASS

    monkeypatch.setattr(
        doctor_mod, "subprocess", _FakeSubprocess(_make_run(importable=set()))
    )
    result = doctor_mod._check_main_venv_leak()
    assert result.status == _PASS, result


def test_probe_fails_when_torch_leaked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """torch importable → FAIL with `torch` named in detail."""
    from tube_scout.cli import doctor as doctor_mod
    from tube_scout.cli.doctor import _FAIL

    monkeypatch.setattr(
        doctor_mod,
        "subprocess",
        _FakeSubprocess(_make_run(importable={"torch"})),
    )
    result = doctor_mod._check_main_venv_leak()
    assert result.status == _FAIL, result
    assert "torch" in result.detail, result.detail


def test_probe_fails_when_sentence_transformers_leaked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """sentence_transformers importable → FAIL named in detail."""
    from tube_scout.cli import doctor as doctor_mod
    from tube_scout.cli.doctor import _FAIL

    monkeypatch.setattr(
        doctor_mod,
        "subprocess",
        _FakeSubprocess(_make_run(importable={"sentence_transformers"})),
    )
    result = doctor_mod._check_main_venv_leak()
    assert result.status == _FAIL, result
    assert "sentence_transformers" in result.detail, result.detail


def test_probe_fails_when_faster_whisper_leaked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """faster_whisper importable → FAIL named in detail."""
    from tube_scout.cli import doctor as doctor_mod
    from tube_scout.cli.doctor import _FAIL

    monkeypatch.setattr(
        doctor_mod,
        "subprocess",
        _FakeSubprocess(_make_run(importable={"faster_whisper"})),
    )
    result = doctor_mod._check_main_venv_leak()
    assert result.status == _FAIL, result
    assert "faster_whisper" in result.detail, result.detail


def test_probe_message_includes_recovery_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FAIL detail must contain the byte-stable recovery command."""
    from tube_scout.cli import doctor as doctor_mod

    monkeypatch.setattr(
        doctor_mod,
        "subprocess",
        _FakeSubprocess(_make_run(importable={"torch"})),
    )
    result = doctor_mod._check_main_venv_leak()
    assert "rm -rf .venv && uv sync" in result.detail, result.detail
