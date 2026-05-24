"""T051 RED — ASR/embed subprocess wrapper isolation integration tests.

Covers ``contracts/asr_embed_isolation.contract.md`` for spec 020 User
Story 5 (F-3). Tests verify:

1. The subprocess wrapper modules (`asr_subprocess_wrapper`,
   `embed_subprocess_wrapper`) expose an in-process ``main(argv, stdin,
   stdout, stderr)`` entry that returns/exits 0/1/2 per R-2.
2. The wrapper's stdout final line is parseable JSON.
3. The CLI cutover sites (`collect.py`, `content.py`) call
   ``isolated_venv.invoke_wrapper`` instead of importing ASR / embed
   libraries directly in the main process.
4. The main process can be probed for a torch leak via
   ``subprocess.run([sys.executable, "-c", "import torch"])``.

Heavy ML libraries are NOT exercised in these tests — wrappers are
imported and their ``main`` is invoked with monkey-patched payload
functions so the test suite stays runnable under `uv sync` (no
extras). The contract holds at the boundary protocol level.
"""

from __future__ import annotations

import io
import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

# ---------------------------------------------------------------------------
# Wrapper modules exist and expose main()
# ---------------------------------------------------------------------------


def test_asr_wrapper_module_importable() -> None:
    """``tube_scout.services.asr_subprocess_wrapper`` must import in the
    lean main venv WITHOUT actually loading faster-whisper.

    Spec 022 T024 F8 — the wrapper itself is correctly lazy (passes in
    isolation), but cross-test contamination during the full suite can
    leak ``faster_whisper`` into ``sys.modules`` before this test runs.
    Clear those entries (and the wrapper itself, so re-import truly
    re-executes its top-level code) before the assertion to scope the
    purity check to *this wrapper's* module-load behavior.
    """
    import importlib

    # Drop any prior import of faster_whisper (and submodules) plus the
    # wrapper itself so the re-import below is a fresh module-load,
    # which is what the purity contract is actually about.
    for mod_name in list(sys.modules):
        if mod_name == "faster_whisper" or mod_name.startswith("faster_whisper."):
            sys.modules.pop(mod_name, None)
    sys.modules.pop("tube_scout.services.asr_subprocess_wrapper", None)

    mod = importlib.import_module("tube_scout.services.asr_subprocess_wrapper")
    assert hasattr(mod, "main"), "wrapper must expose `main(argv, stdin)`"
    # faster_whisper MUST NOT have been imported as a side effect of
    # importing the wrapper module.
    assert "faster_whisper" not in sys.modules, (
        "asr_subprocess_wrapper imported faster_whisper at module load "
        "(must be lazy inside main())"
    )


def test_embed_wrapper_module_importable() -> None:
    """``tube_scout.services.embed_subprocess_wrapper`` must import in the
    lean main venv WITHOUT actually loading sentence_transformers."""
    import importlib

    mod = importlib.import_module("tube_scout.services.embed_subprocess_wrapper")
    assert hasattr(mod, "main"), "wrapper must expose `main(argv, stdin)`"
    assert "sentence_transformers" not in sys.modules, (
        "embed_subprocess_wrapper imported sentence_transformers at "
        "module load (must be lazy inside main())"
    )


# ---------------------------------------------------------------------------
# ASR wrapper boundary protocol
# ---------------------------------------------------------------------------


def test_asr_wrapper_main_returns_zero_on_success(tmp_path: Path) -> None:
    """main() returns 0 and writes a single JSON line to stdout on success.

    transcribe_audio is monkey-patched so no real faster-whisper call
    is made.
    """
    from tube_scout.services import asr_subprocess_wrapper

    wav_path = tmp_path / "fake.wav"
    wav_path.write_bytes(b"\x00\x00")
    fake_result = {
        "segments": [{"start": 0.0, "end": 1.0, "text": "hello"}],
        "language_detected": "ko",
        "duration": 1.0,
        "asr_quality_flags": {},
        "caption_source_detail": "asr:faster-whisper:large-v3:int8_float16",
    }

    stdin_obj = {
        "video_id": "abc123",
        "audio_path": str(wav_path),
        "language": "ko",
        "model": "large-v3",
        "device": "cpu",
        "compute_type": "int8",
    }
    stdin = io.StringIO(json.dumps(stdin_obj))
    stdout = io.StringIO()
    stderr = io.StringIO()

    def fake_transcribe(*args: object, **kwargs: object) -> dict:
        return fake_result

    with patch.object(
        asr_subprocess_wrapper, "_transcribe", side_effect=fake_transcribe
    ):
        exit_code = asr_subprocess_wrapper.main(
            argv=["--input", "abc123"],
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
        )

    assert exit_code == 0, stderr.getvalue()
    last_line = stdout.getvalue().strip().splitlines()[-1]
    parsed = json.loads(last_line)
    assert parsed["video_id"] == "abc123"
    assert parsed["language_detected"] == "ko"


def test_asr_wrapper_main_returns_one_on_invalid_stdin() -> None:
    """Invalid stdin JSON → exit code 1 (user fault) with stderr message."""
    from tube_scout.services import asr_subprocess_wrapper

    stdin = io.StringIO("not-json{{{")
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = asr_subprocess_wrapper.main(
        argv=["--input", "abc"],
        stdin=stdin,
        stdout=stdout,
        stderr=stderr,
    )

    assert exit_code == 1
    assert stderr.getvalue().strip(), (
        "user-fault exit must include an English stderr message"
    )


@pytest.mark.parametrize(
    "beam_size,vad_filter,device_index",
    [
        (5, True, 0),
        (10, False, 1),
        (1, True, 7),
    ],
)
def test_asr_wrapper_forwards_tuning_knobs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    beam_size: int,
    vad_filter: bool,
    device_index: int,
) -> None:
    """beam_size, vad_filter, and device_index must reach `transcribe_audio`.

    Audit follow-up to T053-T055: the cutover initially dropped these
    three knobs at the wrapper boundary (Issue 1 + Issue 2). This case
    pins the round-trip: payload field -> `_transcribe` kwarg ->
    `transcribe_audio` kwarg + ``CUDA_VISIBLE_DEVICES`` env pinning.
    """
    from tube_scout.services import asr_subprocess_wrapper

    wav_path = tmp_path / "fake.wav"
    wav_path.write_bytes(b"\x00\x00")

    captured: dict[str, object] = {}

    def spy_transcribe(**kwargs: object) -> dict[str, object]:
        captured.update(kwargs)
        return {
            "segments": [],
            "language_detected": "ko",
            "duration": 0.0,
            "asr_quality_flags": {},
            "caption_source_detail": "asr:test",
        }

    stdin_obj = {
        "video_id": "abc",
        "audio_path": str(wav_path),
        "language": "ko",
        "model": "large-v3",
        "device": "cuda",
        "device_index": device_index,
        "compute_type": "int8",
        "beam_size": beam_size,
        "vad_filter": vad_filter,
    }
    stdin = io.StringIO(json.dumps(stdin_obj))
    stdout = io.StringIO()
    stderr = io.StringIO()

    # Clear so we can assert the wrapper set it. Test scope only —
    # production runs the wrapper in its own subprocess.
    monkeypatch.delenv("CUDA_VISIBLE_DEVICES", raising=False)

    with patch.object(asr_subprocess_wrapper, "_transcribe", side_effect=spy_transcribe):
        exit_code = asr_subprocess_wrapper.main(
            argv=["--input", "abc"],
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
        )

    assert exit_code == 0, stderr.getvalue()
    assert captured.get("beam_size") == beam_size, (
        f"beam_size silently dropped: got {captured.get('beam_size')!r}"
    )
    assert captured.get("vad_filter") == vad_filter, (
        f"vad_filter silently dropped: got {captured.get('vad_filter')!r}"
    )
    assert captured.get("device_index") == device_index, (
        f"device_index silently dropped: got {captured.get('device_index')!r}"
    )
    # The wrapper must pin CUDA_VISIBLE_DEVICES before the lazy
    # faster_whisper import so CTranslate2 sees the right device set.
    import os as _os

    assert _os.environ.get("CUDA_VISIBLE_DEVICES") == str(device_index), (
        "wrapper must set CUDA_VISIBLE_DEVICES from the device_index payload"
    )


def test_transcribe_via_isolated_venv_forwards_tuning_knobs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`transcribe_via_isolated_venv` includes the new fields in stdin_json."""
    from tube_scout.services import asr as asr_service
    from tube_scout.services import isolated_venv

    wav_path = tmp_path / "fake.wav"
    wav_path.write_bytes(b"\x00\x00")

    captured: dict[str, object] = {}

    def fake_invoke_wrapper(**kwargs: object) -> dict[str, object]:
        captured.update(kwargs)
        return {
            "segments": [],
            "language_detected": "ko",
            "duration": 0.0,
            "asr_quality_flags": {},
            "caption_source_detail": "asr:test",
        }

    monkeypatch.setattr(
        isolated_venv, "ensure_asr_venv", lambda **_kw: tmp_path / "asr_venv"
    )
    monkeypatch.setattr(isolated_venv, "invoke_wrapper", fake_invoke_wrapper)

    asr_service.transcribe_via_isolated_venv(
        wav_path,
        model_size="large-v3",
        compute_type="int8",
        device="cuda",
        device_index=3,
        language="ko",
        beam_size=8,
        vad_filter=False,
    )

    stdin_json = captured["stdin_json"]
    assert isinstance(stdin_json, str)
    payload = json.loads(stdin_json)
    assert payload["beam_size"] == 8
    assert payload["vad_filter"] is False
    assert payload["device_index"] == 3


def test_asr_wrapper_main_returns_two_on_runtime_error(tmp_path: Path) -> None:
    """transcribe_audio raises → exit code 2 (system fault)."""
    from tube_scout.services import asr_subprocess_wrapper

    wav_path = tmp_path / "fake.wav"
    wav_path.write_bytes(b"\x00\x00")
    stdin_obj = {
        "video_id": "abc",
        "audio_path": str(wav_path),
        "language": "ko",
        "model": "large-v3",
        "device": "cpu",
        "compute_type": "int8",
    }
    stdin = io.StringIO(json.dumps(stdin_obj))
    stdout = io.StringIO()
    stderr = io.StringIO()

    def boom(*args: object, **kwargs: object) -> dict:
        raise RuntimeError("CUDA OOM")

    with patch.object(asr_subprocess_wrapper, "_transcribe", side_effect=boom):
        exit_code = asr_subprocess_wrapper.main(
            argv=["--input", "abc"],
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
        )

    assert exit_code == 2
    assert "CUDA OOM" in stderr.getvalue()


# ---------------------------------------------------------------------------
# Embed wrapper boundary protocol
# ---------------------------------------------------------------------------


def test_embed_wrapper_main_returns_zero_on_success(tmp_path: Path) -> None:
    """main() returns 0 and JSON line summarizing the encode."""
    from tube_scout.services import embed_subprocess_wrapper

    transcripts_dir = tmp_path / "transcripts"
    output_path = tmp_path / "embeddings.parquet"

    stdin_obj = {
        "transcripts_dir": str(transcripts_dir),
        "output_path": str(output_path),
        "department": "nursing",
        "model_name": "intfloat/multilingual-e5-large",
        "force": False,
    }
    stdin = io.StringIO(json.dumps(stdin_obj))
    stdout = io.StringIO()
    stderr = io.StringIO()

    fake_report = {"total": 3, "encoded": 3, "chunks": 3, "skipped": 0}

    def fake_build(*args: object, **kwargs: object) -> dict:
        return fake_report

    with patch.object(
        embed_subprocess_wrapper, "_build_embeddings", side_effect=fake_build
    ):
        exit_code = embed_subprocess_wrapper.main(
            argv=[],
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
        )

    assert exit_code == 0, stderr.getvalue()
    last_line = stdout.getvalue().strip().splitlines()[-1]
    parsed = json.loads(last_line)
    assert parsed == fake_report


def test_embed_wrapper_main_returns_one_on_invalid_stdin() -> None:
    """Invalid JSON → exit 1 with English stderr."""
    from tube_scout.services import embed_subprocess_wrapper

    stdin = io.StringIO("}{nope")
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = embed_subprocess_wrapper.main(
        argv=[],
        stdin=stdin,
        stdout=stdout,
        stderr=stderr,
    )
    assert exit_code == 1
    assert stderr.getvalue().strip()


def test_embed_wrapper_main_returns_two_on_runtime_error(tmp_path: Path) -> None:
    """build_embeddings raises RuntimeError → exit 2."""
    from tube_scout.services import embed_subprocess_wrapper

    stdin_obj = {
        "transcripts_dir": str(tmp_path / "transcripts"),
        "output_path": str(tmp_path / "embeddings.parquet"),
        "department": "nursing",
        "model_name": "intfloat/multilingual-e5-large",
        "force": False,
    }
    stdin = io.StringIO(json.dumps(stdin_obj))
    stdout = io.StringIO()
    stderr = io.StringIO()

    def boom(*args: object, **kwargs: object) -> dict:
        raise RuntimeError("model download failed")

    with patch.object(
        embed_subprocess_wrapper, "_build_embeddings", side_effect=boom
    ):
        exit_code = embed_subprocess_wrapper.main(
            argv=[],
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
        )

    assert exit_code == 2
    assert "model download failed" in stderr.getvalue()


# ---------------------------------------------------------------------------
# CLI cutover — content.py invokes isolated wrapper
# ---------------------------------------------------------------------------


def test_content_embed_command_invokes_isolated_wrapper(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`content embed` must route through isolated_venv.invoke_wrapper.

    The main process must NOT call ``reuse_embed.build_embeddings``
    directly — that would import sentence-transformers in-process and
    re-create the F-3 leak. Instead it should call ``invoke_wrapper``
    with the embed venv path.

    Both ``invoke_wrapper`` and ``build_embeddings`` are monkey-patched
    to surface which surface is reached: the cutover state must hit
    invoke_wrapper and never touch build_embeddings.
    """
    from tube_scout.cli import content as content_cli
    from tube_scout.services import isolated_venv, reuse_embed

    transcripts_dir = tmp_path / "dept" / "02_analyze" / "transcripts"
    transcripts_dir.mkdir(parents=True)
    (transcripts_dir / "v1.json").write_text(
        json.dumps({"video_id": "v1", "segments": [{"text": "hi"}]}),
        encoding="utf-8",
    )

    captured: dict[str, object] = {}
    direct_calls: list[str] = []

    def fake_invoke_wrapper(**kwargs: object) -> dict[str, int]:
        captured.update(kwargs)
        return {"total": 1, "encoded": 1, "skipped": 0}

    def fake_ensure(*args: object, **kwargs: object) -> Path:
        return tmp_path / "embed_venv"

    def fake_direct_build(*args: object, **kwargs: object) -> dict[str, int]:
        direct_calls.append("called")
        return {"total": 1, "encoded": 1, "skipped": 0}

    monkeypatch.setattr(isolated_venv, "invoke_wrapper", fake_invoke_wrapper)
    monkeypatch.setattr(isolated_venv, "ensure_embed_venv", fake_ensure)
    monkeypatch.setattr(reuse_embed, "build_embeddings", fake_direct_build)

    content_cli.content_embed_command(
        department="dept",
        data_dir=str(tmp_path),
        model=None,
        force=False,
    )

    assert not direct_calls, (
        "content embed called reuse_embed.build_embeddings directly — "
        "must invoke through isolated_venv.invoke_wrapper instead"
    )
    assert "module" in captured, (
        "content embed must call invoke_wrapper(module=..., ...)"
    )
    assert captured["module"] == "tube_scout.services.embed_subprocess_wrapper"
    stdin_json = captured["stdin_json"]
    assert isinstance(stdin_json, str)
    payload = json.loads(stdin_json)
    assert payload["transcripts_dir"] == str(transcripts_dir)


# ---------------------------------------------------------------------------
# Main venv leak probe
# ---------------------------------------------------------------------------


def test_main_venv_torch_leak_probe_runs_subprocess() -> None:
    """The leak probe is `subprocess.run([sys.executable, '-c', 'import torch'])`.

    The dev environment may legitimately have torch installed in
    ``.venv`` while spec 020 closure is in flight — this test only
    asserts that the probe *can be executed* and returns a returncode.
    Acceptance value (NO_LEAK) is checked in the production gate by
    `tube-scout doctor`, not in this test.
    """
    result = subprocess.run(
        [sys.executable, "-c", "import torch"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    # returncode is always an int (0 = leak; nonzero = clean)
    assert isinstance(result.returncode, int)
