"""Contract test — FR-001 ZB-1 KINETO env inject into embed wrapper.

``tube-scout content embed --department <alias>`` must hand the embed
subprocess an environment that disables PyTorch Kineto's CPU clock
backend, working around the NixOS glibc-2.42-61 + torch wheel
``ApproximateClock`` C10 assert recorded in
``reports/spec021-zero-base-walkthrough.md`` ZB-1.

See ``specs/022-runtime-stability-vocab-cleanup/contracts/embed-wrapper-env-injection.md``.

Constitution I: this test is written **before** the
``cli/content.py::content_embed_command`` patch (spec 022 T009) lands,
and must fail until the env override is applied.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from tube_scout.cli.content import content_app


runner = CliRunner()


def _make_transcript(transcripts_dir: Path, video_id: str) -> None:
    """Write a minimal spec 013 transcript JSON for the embed input."""
    transcripts_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "video_id": video_id,
        "source": "asr:faster-whisper:large-v3:int8_float16",
        "language": "ko",
        "duration": 60.0,
        "segments": [{"start": 0.0, "end": 30.0, "text": "hello"}],
    }
    (transcripts_dir / f"{video_id}.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8"
    )


@pytest.fixture
def fake_embed_venv(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Pretend EMBED_VENV_PATH already exists at a tmp location."""
    venv_dir = tmp_path / "venvs" / "embed"
    (venv_dir / "bin").mkdir(parents=True)
    (venv_dir / "bin" / "python").write_text("# stub", encoding="utf-8")
    monkeypatch.setattr(
        "tube_scout.services.isolated_venv.EMBED_VENV_PATH",
        venv_dir,
    )
    return venv_dir


def _mock_subprocess_success() -> subprocess.CompletedProcess:
    """Build a zero-exit CompletedProcess with a wrapper-shaped stdout."""
    return subprocess.CompletedProcess(
        args=[],
        returncode=0,
        stdout='{"encoded": 1, "skipped": false, "total": 1}\n',
        stderr="",
    )


def test_embed_subprocess_env_contains_kineto_disable(
    fake_embed_venv: Path,
    tmp_path: Path,
) -> None:
    """FR-001: ``subprocess.run`` env must include ``KINETO_DISABLE_CPU_BACKEND=1``."""
    data_dir = tmp_path / "data"
    dept_dir = data_dir / "nursing"
    _make_transcript(dept_dir / "02_analyze" / "transcripts", "vid_00xxxxxx")

    with patch(
        "tube_scout.services.isolated_venv.subprocess.run",
        return_value=_mock_subprocess_success(),
    ) as mock_run:
        result = runner.invoke(
            content_app,
            [
                "embed",
                "--department",
                "nursing",
                "--data-dir",
                str(data_dir),
            ],
        )

    assert result.exit_code == 0, result.output
    assert mock_run.called, "isolated_venv subprocess.run must be invoked"
    env_arg = mock_run.call_args.kwargs.get("env")
    assert env_arg is not None, (
        "subprocess.run must receive env=... (FR-001 KINETO inject)"
    )
    assert env_arg.get("KINETO_DISABLE_CPU_BACKEND") == "1", (
        f"KINETO_DISABLE_CPU_BACKEND must be set to '1'; "
        f"got {env_arg.get('KINETO_DISABLE_CPU_BACKEND')!r}"
    )


def test_embed_preserves_operator_kineto_override(
    fake_embed_venv: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Operator-set ``KINETO_DISABLE_CPU_BACKEND=0`` must NOT be overwritten.

    Mirrors the wrapper contract: the default value is only applied when
    the env var is absent (``setdefault`` semantics). An operator that
    intentionally re-enables the CPU backend keeps their override.
    """
    data_dir = tmp_path / "data"
    dept_dir = data_dir / "nursing"
    _make_transcript(dept_dir / "02_analyze" / "transcripts", "vid_00xxxxxx")

    monkeypatch.setenv("KINETO_DISABLE_CPU_BACKEND", "0")

    with patch(
        "tube_scout.services.isolated_venv.subprocess.run",
        return_value=_mock_subprocess_success(),
    ) as mock_run:
        result = runner.invoke(
            content_app,
            [
                "embed",
                "--department",
                "nursing",
                "--data-dir",
                str(data_dir),
            ],
        )

    assert result.exit_code == 0, result.output
    env_arg = mock_run.call_args.kwargs.get("env")
    assert env_arg is not None
    assert env_arg.get("KINETO_DISABLE_CPU_BACKEND") == "0", (
        "operator override must be preserved (setdefault semantics)"
    )
