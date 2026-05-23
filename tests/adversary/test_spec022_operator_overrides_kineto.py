"""Adversary — OperatorOverridesKineto + KinetoEnvNotLeaking (spec 022 T009 / FR-001).

Motivation
----------
``cli/content.py::content_embed_command`` builds ``env_overrides`` from
``os.environ.copy()`` and calls
``env_overrides.setdefault("KINETO_DISABLE_CPU_BACKEND", "1")``. The
``setdefault`` is load-bearing: it preserves any explicit operator
override (e.g. ``=0`` because they want to repro the old C10 fault for
diagnosis). A future refactor that swaps to plain assignment
(``env_overrides["KINETO_DISABLE_CPU_BACKEND"] = "1"``) would silently
clobber operator intent.

Additional adversary: the env mutation must NOT escape to the parent
``os.environ``. Otherwise downstream code that reads ``os.environ``
after ``content embed`` returns would see a polluted view, breaking
diagnosis flows.

The two spec 022 contract tests under
``tests/contract/test_embed_env_inject.py`` already cover the *happy*
override-preservation case. This adversary surfaces additional edge
cases:

  1. Operator sets KINETO to an empty string (``=""``). ``setdefault``
     considers "" to be a present value — should be preserved verbatim.
  2. Operator sets KINETO to a non-canonical value (e.g. ``"true"``).
     The wrapper must NOT validate or rewrite — pass-through only.
  3. After embed_command runs, ``os.environ["KINETO_DISABLE_CPU_BACKEND"]``
     should be unchanged from before the call (no parent pollution).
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
    transcripts_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "video_id": video_id,
        "source": "asr:faster-whisper:large-v3:int8_float16",
        "language": "ko",
        "duration": 60.0,
        "segments": [{"start": 0.0, "end": 30.0, "text": "hello"}],
    }
    (transcripts_dir / f"{video_id}.json").write_text(
        json.dumps(payload), encoding="utf-8"
    )


@pytest.fixture
def fake_embed_venv(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    venv_dir = tmp_path / "venvs" / "embed"
    (venv_dir / "bin").mkdir(parents=True)
    (venv_dir / "bin" / "python").write_text("# stub", encoding="utf-8")
    monkeypatch.setattr(
        "tube_scout.services.isolated_venv.EMBED_VENV_PATH",
        venv_dir,
    )
    return venv_dir


def _mock_success() -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(
        args=[],
        returncode=0,
        stdout='{"encoded": 1, "skipped": false, "total": 1}\n',
        stderr="",
    )


def test_operator_kineto_empty_string_is_preserved(
    fake_embed_venv: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """``setdefault`` must treat ``""`` as a present value and preserve it.

    A common mistake is to use ``env.get(k) or default`` which would
    overwrite an intentional empty-string override. The spec 022
    implementation uses ``setdefault`` so this should hold.
    """
    data_dir = tmp_path / "data"
    _make_transcript(data_dir / "nursing" / "02_analyze" / "transcripts", "vid_00001")
    monkeypatch.setenv("KINETO_DISABLE_CPU_BACKEND", "")

    with patch(
        "tube_scout.services.isolated_venv.subprocess.run",
        return_value=_mock_success(),
    ) as mock_run:
        result = runner.invoke(
            content_app,
            ["embed", "--department", "nursing", "--data-dir", str(data_dir)],
        )

    assert result.exit_code == 0, result.output
    env_arg = mock_run.call_args.kwargs.get("env")
    assert env_arg is not None
    assert env_arg.get("KINETO_DISABLE_CPU_BACKEND") == "", (
        f"empty-string operator override must be preserved as ''; "
        f"got {env_arg.get('KINETO_DISABLE_CPU_BACKEND')!r}"
    )


def test_operator_kineto_unusual_value_passes_through_unchanged(
    fake_embed_venv: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """The CLI must NOT validate or rewrite the operator value — pass-through."""
    data_dir = tmp_path / "data"
    _make_transcript(data_dir / "nursing" / "02_analyze" / "transcripts", "vid_00001")
    monkeypatch.setenv("KINETO_DISABLE_CPU_BACKEND", "true")

    with patch(
        "tube_scout.services.isolated_venv.subprocess.run",
        return_value=_mock_success(),
    ) as mock_run:
        result = runner.invoke(
            content_app,
            ["embed", "--department", "nursing", "--data-dir", str(data_dir)],
        )

    assert result.exit_code == 0, result.output
    env_arg = mock_run.call_args.kwargs.get("env")
    assert env_arg.get("KINETO_DISABLE_CPU_BACKEND") == "true", (
        f"non-canonical operator value must NOT be rewritten; "
        f"got {env_arg.get('KINETO_DISABLE_CPU_BACKEND')!r}"
    )


def test_embed_does_not_pollute_parent_os_environ(
    fake_embed_venv: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """``env_overrides`` is a local copy; ``os.environ`` must NOT change."""
    data_dir = tmp_path / "data"
    _make_transcript(data_dir / "nursing" / "02_analyze" / "transcripts", "vid_00001")
    monkeypatch.delenv("KINETO_DISABLE_CPU_BACKEND", raising=False)
    before = os.environ.get("KINETO_DISABLE_CPU_BACKEND")
    assert before is None, "precondition — parent env should not carry KINETO"

    with patch(
        "tube_scout.services.isolated_venv.subprocess.run",
        return_value=_mock_success(),
    ):
        runner.invoke(
            content_app,
            ["embed", "--department", "nursing", "--data-dir", str(data_dir)],
        )

    after = os.environ.get("KINETO_DISABLE_CPU_BACKEND")
    assert after is None, (
        f"KINETO leak: parent os.environ should remain unchanged; "
        f"before={before!r}, after={after!r}"
    )
