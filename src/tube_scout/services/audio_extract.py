"""WAV extraction from mp4 via ffmpeg subprocess (spec 013 FR-010~FR-012)."""

from __future__ import annotations

import logging
import subprocess
from pathlib import Path

logger = logging.getLogger(__name__)


def extract_wav_16k_mono(
    mp4_path: Path,
    wav_path: Path,
    *,
    sample_rate: int = 16000,
    codec: str = "pcm_s16le",
    force: bool = False,
    lenient_fallback: bool = True,
) -> Path:
    """Extract mono 16 kHz WAV from mp4 via ffmpeg subprocess.

    On a strict-decode failure (typically a corrupt or truncated source), a
    single tolerant retry runs with ``-err_detect ignore_err -fflags
    +discardcorrupt`` so the readable span is recovered rather than the whole
    file being discarded (handoff ecoinfonix P2-a). A fallback recovery emits a
    WARNING log so the partial decode is traceable.

    Args:
        mp4_path: Input video absolute path (any ffmpeg-decodable container).
        wav_path: Output wav path (parent directory must exist).
        sample_rate: Target sample rate (Hz). faster-whisper recommends 16000.
        codec: Audio codec. pcm_s16le (default) or flac.
        force: True to overwrite existing wav. False skips if wav exists.
        lenient_fallback: True to retry corrupt inputs tolerantly. False fails
            immediately on the strict attempt (preserves pre-0.7.2 behavior).

    Returns:
        wav_path for caller convenience.

    Raises:
        FileNotFoundError: mp4_path does not exist.
        RuntimeError: ffmpeg exits non-zero on both the strict and the lenient
            attempt (stderr included in message).
        subprocess.TimeoutExpired: ffmpeg hung beyond 600 seconds.
    """
    if not mp4_path.exists():
        raise FileNotFoundError(f"mp4 not found: {mp4_path}")

    if wav_path.exists() and not force:
        return wav_path

    def _run(extra_input_flags: list[str]) -> subprocess.CompletedProcess[str]:
        cmd = [
            "ffmpeg",
            "-y",
            *extra_input_flags,
            "-i",
            str(mp4_path),
            "-vn",
            "-ac",
            "1",
            "-ar",
            str(sample_rate),
            "-c:a",
            codec,
            str(wav_path),
        ]
        return subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=600,
        )

    result = _run([])
    if result.returncode == 0:
        return wav_path

    if not lenient_fallback:
        raise RuntimeError(
            f"ffmpeg failed (exit {result.returncode}): {result.stderr[:200]}"
        )

    logger.warning(
        "strict decode failed for %s (exit %d); retrying in lenient mode",
        mp4_path,
        result.returncode,
    )
    lenient = _run(["-err_detect", "ignore_err", "-fflags", "+discardcorrupt"])
    if lenient.returncode != 0:
        raise RuntimeError(
            f"ffmpeg failed (exit {lenient.returncode}): {lenient.stderr[:200]}"
        )

    logger.warning(
        "lenient decode recovered partial audio for %s (partial_decode)", mp4_path
    )
    return wav_path


def cleanup_wav(wav_path: Path, *, keep: bool = False) -> None:
    """Delete WAV unless keep=True. Safe to call when file is absent.

    Args:
        wav_path: Target path to delete.
        keep: True means no-op (maps to CLI --keep-audio).
    """
    if keep:
        return
    try:
        wav_path.unlink(missing_ok=True)
    except (PermissionError, IsADirectoryError) as exc:
        logger.warning("cleanup_wav: could not delete %s: %s", wav_path, exc)
        return


class WavLifecycle:
    """Context manager for integrated mode WAV with guaranteed cleanup.

    Usage:
        with WavLifecycle(mp4_path, wav_dir, video_id, keep=False) as wav_path:
            extract_chromaprint_fingerprint(wav_path)
            transcribe_audio(wav_path, ...)
        # __exit__ deletes wav_path unless keep=True
    """

    def __init__(
        self,
        mp4_path: Path,
        wav_dir: Path,
        video_id: str,
        *,
        keep: bool = False,
    ) -> None:
        self._mp4_path = mp4_path
        self._wav_path = wav_dir / f"{video_id}.wav"
        self._keep = keep

    def __enter__(self) -> Path:
        return self._wav_path

    def __exit__(
        self,
        exc_type: type | None,
        exc_val: BaseException | None,
        exc_tb: object,
    ) -> None:
        try:
            cleanup_wav(self._wav_path, keep=self._keep)
        except (PermissionError, IsADirectoryError) as exc:
            logger.warning(
                "WavLifecycle.__exit__: cleanup failed for %s: %s", self._wav_path, exc
            )
        return None
