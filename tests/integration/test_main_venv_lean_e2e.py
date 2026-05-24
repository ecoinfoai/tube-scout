"""T057 RED — Spec 024 Phase 7 / FR-033 + FR-034 + SC-016: main venv
lean end-to-end gate.

Boots the real ``_check_main_venv_leak`` probe in the current dev
process (NO subprocess mocking) and asserts that it PASSes — i.e. the
main ``.venv`` does NOT carry ``torch`` / ``faster_whisper`` /
``sentence_transformers``. This is the production-runtime gate that
``tube-scout doctor --exit-code`` exposes for operators after T061
removes the ``asr`` default-group leak.

When the dev environment legitimately carries the heavy ML extras
(e.g. an operator opted in via ``uv sync --extra asr`` for local
testing), the assertion would still fire — which is the intended
behavior. The test is therefore marked ``skipif`` for that case so
CI does not surface a phantom regression.
"""

from __future__ import annotations

import subprocess
import sys

import pytest


def _is_lean_venv() -> bool:
    """Probe the main interpreter for any of the three heavy ML modules.

    Returns True iff all three imports fail (lean .venv). The probe is
    intentionally split out so the ``skipif`` reason string explains
    which module leaked when the gate is skipped.
    """
    for module_name in ("torch", "faster_whisper", "sentence_transformers"):
        result = subprocess.run(
            [sys.executable, "-c", f"import {module_name}"],
            capture_output=True,
            timeout=10,
        )
        if result.returncode == 0:
            return False
    return True


@pytest.mark.skipif(
    not _is_lean_venv(),
    reason=(
        "Main .venv carries one of torch / faster_whisper / "
        "sentence_transformers — the lean gate cannot run in this env. "
        "Run `rm -rf .venv && uv sync` to recover."
    ),
)
def test_after_uv_sync_no_extras_passes() -> None:
    """The doctor probe must report PASS when the dev .venv is lean."""
    from tube_scout.cli.doctor import _PASS, _check_main_venv_leak

    result = _check_main_venv_leak()
    assert result.status == _PASS, (
        f"main venv leak detected at runtime: {result.detail}"
    )
