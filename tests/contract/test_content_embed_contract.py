"""Contract tests for ``tube-scout content embed`` (spec 023 R-1 chunked).

The reuse pipeline (spec 011/019/023) expects an embeddings.parquet
input at ``data/<alias>/02_analyze/reuse/embeddings.parquet`` produced
by a caption embedding step. The spec 023 wave (R-1) replaces the
spec 011 single-vector-per-video schema with a chunked
``(video_id, chunk_index, department, chunk_start_token,
chunk_end_token, vector, computed_at)`` multi-row schema consumed by
the Rust worker's chunked tier1 cosine GEMM.

These contracts pin the following:

1. ``tube-scout content embed --help`` exits 0 and advertises
   ``--department``.
2. ``services.reuse_embed`` exports ``DEFAULT_MODEL`` =
   ``"intfloat/multilingual-e5-large"`` and ``EMBEDDING_DIM`` = ``1024``,
   matching the operator decision (2026-05-20).
3. With a monkey-patched fake encoder, running the command against a
   department's transcripts directory writes an embeddings.parquet
   carrying the spec 023 chunked schema (``chunk_index`` column
   present) with at least one row per input transcript.
4. Re-running without ``--force`` is a no-op skip on chunked output;
   with ``--force`` it regenerates.

A separate slow/opt-in test (not here) is the place to exercise the
real 1024-dim model — these contracts must stay fast and offline.
"""

import json
from collections.abc import Iterable
from pathlib import Path

import polars as pl
import pytest
from typer.testing import CliRunner

from tube_scout.cli.content import content_app

runner = CliRunner()


def _write_transcript(path: Path, video_id: str, text: str) -> None:
    """Write a minimal spec 013 transcript JSON for use as fixture input."""
    payload = {
        "video_id": video_id,
        "source": "asr:faster-whisper:large-v3:int8_float16",
        "language": "ko",
        "duration": 600.0,
        "segments": [
            {"start": 0.0, "end": 30.0, "text": text},
        ],
    }
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


class _FakeTokenizer:
    """Token-passthrough tokenizer for deterministic chunked encoder fakes.

    One token per whitespace-delimited word — predictable token counts
    drive the spec 023 sliding-window chunker without paying for a
    downloaded SentencePiece model.
    """

    def encode(self, text: str, add_special_tokens: bool = False) -> list[int]:
        return [abs(hash(w)) % 32000 for w in text.split()]

    def decode(self, ids: list[int]) -> str:
        return " ".join(f"t{i}" for i in ids)


class _FakeEncoder:
    """Deterministic offline stand-in for sentence-transformers ``encode``.

    Returns a fixed-dimension vector derived from the input text length
    so that the test does not depend on a downloaded model. Exposes a
    minimal ``tokenizer`` so :func:`reuse_embed.build_chunked_embeddings`
    can slide its window without a real SentencePiece model.
    """

    def __init__(self, dim: int) -> None:
        self._dim = dim
        self.tokenizer = _FakeTokenizer()

    def encode(
        self,
        texts: list[str] | str,
        *,
        normalize_embeddings: bool = True,
        batch_size: int = 32,
        show_progress_bar: bool = False,
    ) -> list[list[float]]:
        if isinstance(texts, str):
            texts = [texts]
        out: list[list[float]] = []
        for t in texts:
            seed = float((len(t) % 7) + 1) / 7.0
            out.append([seed] * self._dim)
        return out


def _stub_loader(model_name: str) -> _FakeEncoder:
    """Replacement for ``services.reuse_embed._load_encoder``.

    Bound at test-injection time via monkeypatch so the production code
    path stays unchanged.
    """
    from tube_scout.services import reuse_embed

    return _FakeEncoder(dim=reuse_embed.EMBEDDING_DIM)


@pytest.fixture
def nursing_transcripts(tmp_path: Path) -> Path:
    """Create a fixture data tree with 3 transcripts under nursing/."""
    transcripts_dir = tmp_path / "data" / "nursing" / "02_analyze" / "transcripts"
    transcripts_dir.mkdir(parents=True, exist_ok=True)
    _write_transcript(transcripts_dir / "vidA.json", "vidA", "안녕하세요 강의 시작입니다")
    _write_transcript(transcripts_dir / "vidB.json", "vidB", "두 번째 영상의 본문입니다")
    _write_transcript(transcripts_dir / "vidC.json", "vidC", "세 번째 영상")
    return tmp_path


@pytest.fixture
def stub_embed_isolation(monkeypatch: pytest.MonkeyPatch) -> None:
    """Route invoke_wrapper back to in-process chunked build (spec 023).

    The post-spec-023 ``content embed`` shells out to the isolated
    ``[embed]`` venv via ``isolated_venv.invoke_wrapper``, which then
    invokes ``reuse_embed.build_chunked_embeddings``. For these
    contract tests we want the *contract output* (parquet on disk)
    without paying the cost of spawning a real subprocess — so the
    wrapper invocation is short-circuited to call
    ``build_chunked_embeddings`` in-process, which the per-test
    ``_load_encoder`` monkeypatch already covers.
    """
    from tube_scout.services import isolated_venv, reuse_embed

    def _fake_ensure(*, force_resync: bool = False) -> Path:
        return Path("/tmp/embed-venv-fixture")

    def _fake_invoke_wrapper(
        *,
        venv_path: Path,
        module: str,
        stdin_json: str,
        timeout: float,
        env: dict[str, str] | None = None,
    ) -> dict[str, int]:
        payload = json.loads(stdin_json)
        return reuse_embed.build_chunked_embeddings(
            transcripts_dir=Path(payload["transcripts_dir"]),
            output_path=Path(payload["output_path"]),
            department=payload["department"],
            model_name=payload["model_name"],
            force=bool(payload.get("force", False)),
        )

    monkeypatch.setattr(isolated_venv, "ensure_embed_venv", _fake_ensure)
    monkeypatch.setattr(isolated_venv, "invoke_wrapper", _fake_invoke_wrapper)


def test_embed_command_is_registered() -> None:
    """``content embed --help`` exists and lists ``--department``.

    Guards against the regression that originally surfaced this fix
    (spec 019 reuse CLI advertised a non-existent command).
    """
    result = runner.invoke(content_app, ["embed", "--help"])
    assert result.exit_code == 0, result.output
    assert "--department" in result.output


def test_default_model_is_multilingual_e5_large() -> None:
    """``DEFAULT_MODEL`` constant pins the operator-decided model."""
    from tube_scout.services import reuse_embed

    assert reuse_embed.DEFAULT_MODEL == "intfloat/multilingual-e5-large"
    assert reuse_embed.EMBEDDING_DIM == 1024


def test_embed_writes_parquet_with_contract_schema(
    nursing_transcripts: Path,
    monkeypatch: pytest.MonkeyPatch,
    stub_embed_isolation: None,
) -> None:
    """3 transcripts in → chunked parquet out per spec 023 R-1 schema."""
    from tube_scout.services import reuse_embed

    monkeypatch.setattr(reuse_embed, "_load_encoder", _stub_loader)

    result = runner.invoke(
        content_app,
        [
            "embed",
            "--department",
            "nursing",
            "--data-dir",
            str(nursing_transcripts / "data"),
        ],
    )
    assert result.exit_code == 0, result.output

    parquet_path = (
        nursing_transcripts
        / "data"
        / "nursing"
        / "02_analyze"
        / "reuse"
        / "embeddings.parquet"
    )
    assert parquet_path.exists(), f"expected parquet at {parquet_path}"

    df = pl.read_parquet(parquet_path)
    # Spec 023 chunked schema: every short caption yields exactly one
    # chunk row (n <= window=256), so 3 transcripts → 3 chunk rows.
    expected_cols = {
        "video_id",
        "chunk_index",
        "department",
        "chunk_start_token",
        "chunk_end_token",
        "vector",
    }
    assert expected_cols.issubset(set(df.columns)), (
        f"expected chunked schema cols {expected_cols}, got {df.columns}"
    )
    assert df.schema["video_id"] == pl.Utf8
    assert df.schema["chunk_index"] == pl.Int32
    assert set(df["video_id"].to_list()) == {"vidA", "vidB", "vidC"}
    assert df.height >= 3

    first_vec: Iterable[float] = df["vector"][0].to_list()
    assert len(list(first_vec)) == 1024, (
        "embedding dimension must equal EMBEDDING_DIM (1024)"
    )


def test_embed_is_idempotent_without_force(
    nursing_transcripts: Path,
    monkeypatch: pytest.MonkeyPatch,
    stub_embed_isolation: None,
) -> None:
    """Second invocation without ``--force`` does not rewrite the parquet."""
    from tube_scout.services import reuse_embed

    monkeypatch.setattr(reuse_embed, "_load_encoder", _stub_loader)

    args = [
        "embed",
        "--department",
        "nursing",
        "--data-dir",
        str(nursing_transcripts / "data"),
    ]
    first = runner.invoke(content_app, args)
    assert first.exit_code == 0, first.output

    parquet_path = (
        nursing_transcripts
        / "data"
        / "nursing"
        / "02_analyze"
        / "reuse"
        / "embeddings.parquet"
    )
    mtime_before = parquet_path.stat().st_mtime_ns

    second = runner.invoke(content_app, args)
    assert second.exit_code == 0, second.output
    mtime_after = parquet_path.stat().st_mtime_ns

    assert mtime_after == mtime_before, (
        "expected idempotent skip when parquet already covers transcripts"
    )


def test_embed_force_regenerates(
    nursing_transcripts: Path,
    monkeypatch: pytest.MonkeyPatch,
    stub_embed_isolation: None,
) -> None:
    """``--force`` rewrites the parquet even if it already exists."""
    from tube_scout.services import reuse_embed

    monkeypatch.setattr(reuse_embed, "_load_encoder", _stub_loader)

    base_args = [
        "embed",
        "--department",
        "nursing",
        "--data-dir",
        str(nursing_transcripts / "data"),
    ]
    first = runner.invoke(content_app, base_args)
    assert first.exit_code == 0, first.output

    parquet_path = (
        nursing_transcripts
        / "data"
        / "nursing"
        / "02_analyze"
        / "reuse"
        / "embeddings.parquet"
    )
    mtime_before = parquet_path.stat().st_mtime_ns

    forced = runner.invoke(content_app, [*base_args, "--force"])
    assert forced.exit_code == 0, forced.output
    mtime_after = parquet_path.stat().st_mtime_ns
    assert mtime_after > mtime_before, "--force must rewrite the parquet"


def test_embed_missing_transcripts_dir_fails_clearly(tmp_path: Path) -> None:
    """Boundary: missing transcripts dir must exit non-zero with a hint."""
    result = runner.invoke(
        content_app,
        [
            "embed",
            "--department",
            "ghost",
            "--data-dir",
            str(tmp_path / "data"),
        ],
    )
    assert result.exit_code != 0
    assert "transcripts" in result.output.lower() or "ghost" in result.output.lower()
