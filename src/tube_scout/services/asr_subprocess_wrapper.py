"""ASR subprocess wrapper for spec 020 F-3 venv isolation (T053).

Implements the wrapper-process side of the
``contracts/asr_embed_isolation.contract.md`` protocol (R-2):

- **Input**: argv (``--input <video_id>``) + a single-line JSON stdin
  payload carrying ``video_id`` + ``audio_path`` + ``language`` +
  ``model`` + ``device`` + ``device_index`` + ``compute_type`` +
  ``beam_size`` + ``vad_filter``. The four extra knobs reach
  :func:`tube_scout.services.asr.transcribe_audio` unchanged so caller
  flags (``--beam-size``, ``--vad-filter``, GPU index) are honored.
- **Output**: one JSON line on stdout describing the transcription
  result, then exit 0. Earlier stderr lines may carry progress events.
- **Exit codes**: 0 = success, 1 = user fault (bad input JSON, missing
  audio file), 2 = system fault (ASR engine failure, CUDA OOM, etc.).
  Every non-zero exit writes an English message to stderr.

The wrapper is callable two ways:

- ``python -m tube_scout.services.asr_subprocess_wrapper --input <vid>``
  inside the ASR isolated venv (`~/.cache/tube-scout/venvs/asr/`),
  invoked by ``isolated_venv.invoke_wrapper`` from the main process.
- Directly via ``main(argv, stdin, stdout, stderr)`` from tests so the
  protocol can be exercised without spawning a subprocess.

``faster_whisper`` and ``tube_scout.services.asr`` are imported lazily
**inside** :func:`_transcribe`. The module body imports only the
stdlib so importing this file in the main lean venv is free. The
lazy import is *deferred until after* ``CUDA_VISIBLE_DEVICES`` is set
from the ``device_index`` stdin field — faster-whisper / CTranslate2
read the env var at module load time and binding it later has no
effect.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import IO, Any


def _transcribe(
    *,
    audio_path: Path,
    language: str,
    model: str,
    device: str,
    device_index: int,
    compute_type: str,
    beam_size: int,
    vad_filter: bool,
) -> dict[str, Any]:
    """Run the real ASR pipeline and return its JSON-serializable dict.

    Lazy imports ``tube_scout.services.asr`` so the wrapper module
    itself stays lean. The returned dict mirrors
    :class:`tube_scout.services.asr.TranscribeResult` fields.

    Args:
        audio_path: Path to a 16 kHz mono WAV file.
        language: Forced transcription language (e.g. ``"ko"``).
        model: Whisper model size (e.g. ``"large-v3"``).
        device: ``"cuda"`` or ``"cpu"``.
        device_index: GPU device index forwarded to faster-whisper.
            ``CUDA_VISIBLE_DEVICES`` is also pinned in :func:`main`
            before this lazy import runs so the visible-device set
            matches.
        compute_type: Quantization type (e.g. ``"int8_float16"``).
        beam_size: Beam search width.
        vad_filter: Enable silero-VAD filtering (spec 013 FR-017
            default ``True``).

    Returns:
        Dict with ``segments``, ``language_detected``, ``duration``,
        ``asr_quality_flags`` (model_dump'd), and
        ``caption_source_detail``.

    Raises:
        FileNotFoundError: ``audio_path`` is absent.
        RuntimeError: Underlying ASR engine failure.
    """
    from tube_scout.services.asr import transcribe_audio  # noqa: PLC0415

    result = transcribe_audio(
        audio_path,
        model_size=model,  # type: ignore[arg-type]
        compute_type=compute_type,  # type: ignore[arg-type]
        device=device,  # type: ignore[arg-type]
        device_index=device_index,
        language=language,
        beam_size=beam_size,
        vad_filter=vad_filter,
    )
    return {
        "segments": result.segments,
        "language_detected": result.language_detected,
        "duration": result.duration,
        "asr_quality_flags": result.asr_quality_flags.model_dump(),
        "caption_source_detail": result.caption_source_detail,
    }


def _parse_argv(argv: list[str]) -> argparse.Namespace:
    """Parse wrapper argv. ``--input <video_id>`` is optional.

    The authoritative source of ``video_id`` is the stdin JSON payload
    (per research.md R-2). The argv flag is preserved as an optional
    echo for manual invocations like
    ``python -m tube_scout.services.asr_subprocess_wrapper --input vid42``.
    """
    parser = argparse.ArgumentParser(
        prog="tube_scout.services.asr_subprocess_wrapper",
        description="Isolated-venv ASR wrapper (spec 020 F-3).",
    )
    parser.add_argument(
        "--input",
        required=False,
        default=None,
        help=(
            "Optional video id echo. Falls back to ``video_id`` field of "
            "the stdin JSON payload when omitted."
        ),
    )
    return parser.parse_args(argv)


def main(
    argv: list[str],
    stdin: IO[str],
    stdout: IO[str],
    stderr: IO[str],
) -> int:
    """Wrapper entry point.

    Reads a single-line JSON object from ``stdin``, invokes the ASR
    pipeline via :func:`_transcribe`, and writes a single JSON result
    line to ``stdout``.

    Args:
        argv: Argv minus the program name (``sys.argv[1:]`` equivalent).
        stdin: Wrapper stdin stream.
        stdout: Wrapper stdout stream.
        stderr: Wrapper stderr stream.

    Returns:
        Exit code 0 (success), 1 (user fault), or 2 (system fault).
    """
    try:
        ns = _parse_argv(argv)
    except SystemExit:
        # argparse already wrote a usage message to stderr.
        return 1

    raw = stdin.read()
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        stderr.write(f"invalid stdin JSON: {exc}\n")
        return 1

    if not isinstance(payload, dict):
        stderr.write(
            f"stdin payload must be a JSON object, got {type(payload).__name__}\n"
        )
        return 1

    try:
        audio_path = Path(payload["audio_path"])
        language = str(payload.get("language", "ko"))
        model = str(payload.get("model", "large-v3"))
        device = str(payload.get("device", "cuda"))
        device_index = int(payload.get("device_index", 0))
        compute_type = str(payload.get("compute_type", "int8_float16"))
        beam_size = int(payload.get("beam_size", 5))
        vad_filter = bool(payload.get("vad_filter", True))
    except (KeyError, TypeError, ValueError) as exc:
        stderr.write(f"stdin payload field error: {exc}\n")
        return 1

    if not audio_path.exists():
        stderr.write(f"audio file not found: {audio_path}\n")
        return 1

    # Pin the visible GPU set BEFORE the lazy faster_whisper import
    # inside _transcribe. CTranslate2 reads CUDA_VISIBLE_DEVICES at
    # module load time; binding it after `import faster_whisper` has
    # no effect on the runtime device selection.
    if device == "cuda":
        os.environ["CUDA_VISIBLE_DEVICES"] = str(device_index)

    try:
        result = _transcribe(
            audio_path=audio_path,
            language=language,
            model=model,
            device=device,
            device_index=device_index,
            compute_type=compute_type,
            beam_size=beam_size,
            vad_filter=vad_filter,
        )
    except FileNotFoundError as exc:
        stderr.write(f"audio file not found during transcription: {exc}\n")
        return 1
    except Exception as exc:  # noqa: BLE001  (boundary catches need wide net)
        stderr.write(f"ASR transcription failed: {exc}\n")
        return 2

    result["video_id"] = ns.input or payload.get("video_id")
    stdout.write(json.dumps(result, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], sys.stdin, sys.stdout, sys.stderr))
