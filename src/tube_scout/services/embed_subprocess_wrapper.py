"""Embed subprocess wrapper for spec 020 F-3 venv isolation (T054).

Mirror of :mod:`asr_subprocess_wrapper` for the
``sentence-transformers`` (caption-embedding) stage. Implements the
same R-2 boundary protocol — argv (none required) + stdin JSON +
stdout JSON line + exit 0/1/2.

The wrapper expects this stdin payload::

    {
        "transcripts_dir": "<absolute path to transcripts dir>",
        "output_path": "<absolute path to embeddings.parquet>",
        "department": "<spec 020 권위 alias, e.g. nursing>",
        "model_name": "<HuggingFace model id>",  // optional
        "force": false                            // optional
    }

It returns ``{"total": N, "encoded": K, "chunks": M, "skipped": 0|1}``
on stdout — the same dict that
``tube_scout.services.reuse_embed.build_chunked_embeddings`` returns
directly. Spec 023 R-1 wire-up: this wrapper now invokes the chunked
build (영상×chunk multi-row schema) instead of the legacy spec 011
flat surface so ``tube-scout doctor``'s
``Embedding chunked schema`` probe lands on the chunked column once an
operator runs ``content embed``.

``sentence_transformers`` and the heavy ``reuse_embed`` module are
imported lazily inside :func:`_build_embeddings`, so this file is
importable in the main lean venv.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import IO, Any


def _build_embeddings(
    *,
    transcripts_dir: Path,
    output_path: Path,
    department: str,
    model_name: str,
    force: bool,
) -> dict[str, int]:
    """Invoke ``reuse_embed.build_chunked_embeddings`` with the given args.

    Lazy import so the wrapper module is free to import in the main
    venv. Spec 023 R-1: the chunked builder produces the
    ``(video_id, chunk_index, department, chunk_start_token,
    chunk_end_token, vector, computed_at)`` schema required by the
    Rust worker's chunked tier1 cosine GEMM (max-pool per pair).
    """
    from tube_scout.services import reuse_embed  # noqa: PLC0415

    return reuse_embed.build_chunked_embeddings(
        transcripts_dir=transcripts_dir,
        output_path=output_path,
        department=department,
        model_name=model_name,
        force=force,
    )


def _parse_argv(argv: list[str]) -> argparse.Namespace:
    """Parse wrapper argv. Currently no required flags.

    A ``--`` (no-args) call is the typical invocation pattern;
    parameters live in the stdin JSON payload.
    """
    parser = argparse.ArgumentParser(
        prog="tube_scout.services.embed_subprocess_wrapper",
        description="Isolated-venv embed wrapper (spec 020 F-3).",
    )
    return parser.parse_args(argv)


def main(
    argv: list[str],
    stdin: IO[str],
    stdout: IO[str],
    stderr: IO[str],
) -> int:
    """Wrapper entry point.

    Args:
        argv: Argv minus the program name.
        stdin: Wrapper stdin stream carrying a single JSON object.
        stdout: Wrapper stdout stream. Receives one JSON result line on
            success.
        stderr: Wrapper stderr stream. Receives a one-line English
            message on any non-zero exit.

    Returns:
        Exit code 0 (success), 1 (user fault), or 2 (system fault).
    """
    try:
        _parse_argv(argv)
    except SystemExit:
        return 1

    raw = stdin.read()
    try:
        payload: Any = json.loads(raw)
    except json.JSONDecodeError as exc:
        stderr.write(f"invalid stdin JSON: {exc}\n")
        return 1

    if not isinstance(payload, dict):
        stderr.write(
            f"stdin payload must be a JSON object, got {type(payload).__name__}\n"
        )
        return 1

    try:
        transcripts_dir = Path(payload["transcripts_dir"])
        output_path = Path(payload["output_path"])
        department = str(payload["department"])
    except KeyError as exc:
        stderr.write(f"stdin payload missing key: {exc}\n")
        return 1

    model_name = str(
        payload.get("model_name", "intfloat/multilingual-e5-large")
    )
    force = bool(payload.get("force", False))

    try:
        report = _build_embeddings(
            transcripts_dir=transcripts_dir,
            output_path=output_path,
            department=department,
            model_name=model_name,
            force=force,
        )
    except (FileNotFoundError, ValueError) as exc:
        stderr.write(f"embed input invalid: {exc}\n")
        return 1
    except Exception as exc:  # noqa: BLE001  (boundary catches need wide net)
        stderr.write(f"embed pipeline failed: {exc}\n")
        return 2

    stdout.write(json.dumps(report, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], sys.stdin, sys.stdout, sys.stderr))
