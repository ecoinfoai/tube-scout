"""Unit tests for ``validate_caption_embedding_frame`` (spec 020 T007).

Mirrors data-model.md E-2. The validator is a read-only schema check
over a polars DataFrame — it does NOT mutate the frame. It raises
``ValueError`` on the first violation with a message naming the
column / row that triggered the failure (Constitution II Fail-Fast).
"""

from __future__ import annotations

import subprocess
import sys
from datetime import UTC, datetime

import polars as pl
import pytest


def _zero_embedding(dim: int) -> list[float]:
    return [0.0] * dim


def _valid_frame(
    *,
    n_rows: int = 3,
    embedding_dim: int | None = None,
    caption_source: str | list[str] = "takeout",
    text_hash: str | None = None,
    model_name: str | None = None,
) -> pl.DataFrame:
    from tube_scout.models.caption_embedding import DEFAULT_MODEL, EMBEDDING_DIM

    dim = embedding_dim if embedding_dim is not None else EMBEDDING_DIM
    sources = (
        [caption_source] * n_rows
        if isinstance(caption_source, str)
        else caption_source
    )
    hashes = [text_hash or ("a" * 64) for _ in range(n_rows)]
    models = [model_name or DEFAULT_MODEL for _ in range(n_rows)]
    return pl.DataFrame(
        {
            "video_id": [f"vid{i:08d}aaa" for i in range(n_rows)],
            "language": ["ko"] * n_rows,
            "embedding": [_zero_embedding(dim) for _ in range(n_rows)],
            "model_name": models,
            "caption_source": sources,
            "text_hash": hashes,
            "created_at": [datetime.now(UTC) for _ in range(n_rows)],
        }
    )


class TestModuleConstants:
    def test_embedding_dim_is_1024(self) -> None:
        from tube_scout.models.caption_embedding import EMBEDDING_DIM

        assert EMBEDDING_DIM == 1024

    def test_default_model_is_multilingual_e5_large(self) -> None:
        from tube_scout.models.caption_embedding import DEFAULT_MODEL

        assert DEFAULT_MODEL == "intfloat/multilingual-e5-large"


class TestValidFrame:
    def test_valid_three_row_frame_passes(self) -> None:
        from tube_scout.models.caption_embedding import (
            validate_caption_embedding_frame,
        )

        df = _valid_frame()
        # Returns None on success; no exception raised.
        assert validate_caption_embedding_frame(df) is None

    def test_each_allowed_caption_source_passes(self) -> None:
        from tube_scout.models.caption_embedding import (
            validate_caption_embedding_frame,
        )

        df = _valid_frame(
            n_rows=3,
            caption_source=["takeout", "asr", "youtube_api"],
        )
        assert validate_caption_embedding_frame(df) is None


class TestMissingColumn:
    @pytest.mark.parametrize(
        "missing_col",
        [
            "video_id",
            "language",
            "embedding",
            "model_name",
            "caption_source",
            "text_hash",
            "created_at",
        ],
    )
    def test_missing_column_raises_naming_it(self, missing_col: str) -> None:
        from tube_scout.models.caption_embedding import (
            validate_caption_embedding_frame,
        )

        df = _valid_frame().drop(missing_col)
        with pytest.raises(ValueError, match=missing_col):
            validate_caption_embedding_frame(df)


class TestWrongType:
    def test_video_id_int_rejected(self) -> None:
        from tube_scout.models.caption_embedding import (
            validate_caption_embedding_frame,
        )

        df = _valid_frame()
        bad = df.with_columns(
            pl.Series("video_id", list(range(df.height))).cast(pl.Int64)
        )
        with pytest.raises(ValueError, match="video_id"):
            validate_caption_embedding_frame(bad)

    def test_embedding_list_of_int_rejected(self) -> None:
        from tube_scout.models.caption_embedding import (
            EMBEDDING_DIM,
            validate_caption_embedding_frame,
        )

        df = pl.DataFrame(
            {
                "video_id": ["vid00000001"],
                "language": ["ko"],
                "embedding": [[0] * EMBEDDING_DIM],
                "model_name": ["intfloat/multilingual-e5-large"],
                "caption_source": ["takeout"],
                "text_hash": ["a" * 64],
                "created_at": [datetime.now(UTC)],
            },
            schema={
                "video_id": pl.Utf8,
                "language": pl.Utf8,
                "embedding": pl.List(pl.Int64),
                "model_name": pl.Utf8,
                "caption_source": pl.Utf8,
                "text_hash": pl.Utf8,
                "created_at": pl.Datetime,
            },
        )
        with pytest.raises(ValueError, match="embedding"):
            validate_caption_embedding_frame(df)


class TestEmbeddingLengthMismatch:
    @pytest.mark.parametrize("bad_dim", [0, 1, 512, 1023, 1025, 2048])
    def test_wrong_embedding_length_raises(self, bad_dim: int) -> None:
        from tube_scout.models.caption_embedding import (
            validate_caption_embedding_frame,
        )

        df = _valid_frame(embedding_dim=bad_dim)
        with pytest.raises(ValueError, match="embedding"):
            validate_caption_embedding_frame(df)


class TestCaptionSourceOutsideSet:
    @pytest.mark.parametrize(
        "bad_source",
        ["api", "manual", "auto", "TAKEOUT", "", "youtube"],
    )
    def test_unknown_caption_source_raises(self, bad_source: str) -> None:
        from tube_scout.models.caption_embedding import (
            validate_caption_embedding_frame,
        )

        df = _valid_frame(caption_source=bad_source)
        with pytest.raises(ValueError, match="caption_source"):
            validate_caption_embedding_frame(df)


class TestTextHashFormat:
    @pytest.mark.parametrize(
        "bad_hash",
        [
            "short",
            "a" * 63,  # 63 chars (one short)
            "a" * 65,  # 65 chars (one long)
            "g" * 64,  # 'g' is not valid hex
            "A" * 64,  # uppercase hex
        ],
    )
    def test_wrong_text_hash_raises(self, bad_hash: str) -> None:
        from tube_scout.models.caption_embedding import (
            validate_caption_embedding_frame,
        )

        df = _valid_frame(text_hash=bad_hash)
        with pytest.raises(ValueError, match="text_hash"):
            validate_caption_embedding_frame(df)


class TestConstantsTripwire:
    """Defense-in-depth for the EMBEDDING_DIM / DEFAULT_MODEL tripwire.

    The module replaces ``assert`` with ``if/raise RuntimeError`` so the
    single-source-of-truth check survives ``python -O`` stripping. Verify
    that under the optimized interpreter the import still resolves and
    the constants are visible with the correct values.
    """

    def test_constants_locked_under_optimize_o(self) -> None:
        result = subprocess.run(
            [
                sys.executable,
                "-O",
                "-c",
                "from tube_scout.models.caption_embedding import "
                "EMBEDDING_DIM, DEFAULT_MODEL; "
                "print(EMBEDDING_DIM); print(DEFAULT_MODEL)",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, (
            f"python -O import failed.\nstdout: {result.stdout}\n"
            f"stderr: {result.stderr}"
        )
        lines = result.stdout.strip().splitlines()
        assert lines[0] == "1024", (
            f"EMBEDDING_DIM under -O should be 1024, got {lines[0]!r}"
        )
        assert lines[1] == "intfloat/multilingual-e5-large", (
            f"DEFAULT_MODEL under -O should be the pinned model, "
            f"got {lines[1]!r}"
        )


class TestPolarsDtypeEquality:
    """Lock the polars >= 1.0 naive-equality assumption.

    The validator simplification (Option b of code-review I-1) removed
    the ``_dtype_matches`` helper because polars >= 1.0 normalizes
    parameterized dtypes so ``actual == expected`` works directly. If a
    future polars upgrade re-introduces the pre-1.0 distinction, these
    tests fail loudly and the validator must reintroduce a helper.
    """

    def test_dtype_naive_equality_holds_for_all_expected_types(self) -> None:
        df = pl.DataFrame(
            {
                "video_id": ["vid00000001"],
                "language": ["ko"],
                "embedding": [[0.0] * 4],
                "model_name": ["m"],
                "caption_source": ["takeout"],
                "text_hash": ["a" * 64],
                "created_at": [datetime.now(UTC)],
            }
        )
        # Bare-class form (what the validator currently uses).
        assert df.schema["video_id"] == pl.Utf8
        assert df.schema["language"] == pl.Utf8
        assert df.schema["embedding"] == pl.List(pl.Float64)
        assert df.schema["model_name"] == pl.Utf8
        assert df.schema["caption_source"] == pl.Utf8
        assert df.schema["text_hash"] == pl.Utf8
        assert df.schema["created_at"] == pl.Datetime

    def test_datetime_class_equals_parameterized_instance(self) -> None:
        # The single brittle case in pre-1.0 polars — locked here so a
        # regression is caught at the unit-test layer rather than via a
        # mysterious ValueError from the validator at integration time.
        assert pl.Datetime == pl.Datetime()
        assert pl.Datetime == pl.Datetime(time_unit="us")
