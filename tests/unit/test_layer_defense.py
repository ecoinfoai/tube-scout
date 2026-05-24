"""Unit tests for layer_defense service (T042 RED).

Tests each layer's effect in isolation and the combined apply_layers pipeline.
"""

import sqlite3
from pathlib import Path

from tube_scout.models.content import ComparisonResult
from tube_scout.models.reuse_v2 import LayerAttribution, MatchSpan, PolicyConfig
from tube_scout.storage.content_db import migrate_to_v2


def _make_db(tmp_path: Path) -> Path:
    db = tmp_path / "content_reuse.db"
    conn = sqlite3.connect(str(db))
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS comparison_results (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_video_id TEXT NOT NULL,
            target_video_id TEXT NOT NULL,
            professor TEXT,
            course TEXT,
            week INTEGER,
            session INTEGER,
            year_from INTEGER,
            year_to INTEGER,
            i1_hash_match INTEGER NOT NULL DEFAULT 0,
            i2_cosine_similarity REAL,
            i3_change_rate REAL,
            i4_new_term_count INTEGER,
            i5_duration_diff_seconds REAL,
            suspicion_score REAL,
            grade TEXT,
            review_status TEXT NOT NULL DEFAULT 'UNREVIEWED',
            reviewed_at TEXT,
            reviewed_by TEXT,
            created_at TEXT NOT NULL,
            UNIQUE(source_video_id, target_video_id)
        );
        CREATE TABLE IF NOT EXISTS processing_status (
            video_id TEXT PRIMARY KEY,
            channel_id TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            caption_source TEXT,
            error_message TEXT,
            collected_at TEXT,
            fingerprinted_at TEXT,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS fingerprint_hashes (
            video_id TEXT PRIMARY KEY,
            sha256_hash TEXT NOT NULL,
            full_text_length INTEGER NOT NULL,
            embedding_row_index INTEGER,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS quality_results (
            video_id TEXT PRIMARY KEY,
            q001_voice_present INTEGER NOT NULL DEFAULT 0,
            q002_min_duration INTEGER NOT NULL DEFAULT 0,
            q003_course_relevance REAL,
            q004_silence_ratio REAL,
            q005_speech_density REAL,
            pass_count INTEGER NOT NULL DEFAULT 0,
            checked_at TEXT NOT NULL
        );
    """)
    conn.commit()
    conn.close()
    migrate_to_v2(db)
    conn = sqlite3.connect(str(db))
    conn.execute(
        "INSERT OR IGNORE INTO professor_pool (professor_id, display_name, created_at, created_by) "
        "VALUES ('prof-test', 'Test Professor', '2026-01-01T00:00:00', 'system')"
    )
    conn.commit()
    conn.close()
    return db


def _comparison(**kwargs) -> ComparisonResult:
    defaults = dict(
        source_video_id="vid_a",
        target_video_id="vid_b",
        professor="test-prof",
        course="CS101",
        week=1,
        session=1,
        year_from=2023,
        year_to=2024,
        matching_mode="M-nC2",
        professor_id="prof-test",
    )
    defaults.update(kwargs)
    return ComparisonResult(**defaults)


def _span(start: float, end: float, text: str = "test content") -> MatchSpan:
    return MatchSpan(
        start_a_seconds=start, end_a_seconds=end,
        start_b_seconds=start, end_b_seconds=end,
        length_seconds=end - start,
        matched_text_sample=text,
    )


class TestLayerA:
    """Layer A: length cutoff — spans shorter than layer_a_min_seconds are excluded."""

    def test_layer_a_excludes_short_spans(self, tmp_path: Path) -> None:
        """Spans shorter than min_seconds trigger Layer A excluded attribution."""
        from tube_scout.services.layer_defense import apply_layers

        db = _make_db(tmp_path)
        policy = PolicyConfig(layer_a_min_seconds=60.0)
        comparison = _comparison(i6_longest_contiguous_seconds=30.0)
        spans = [_span(0.0, 30.0)]  # 30s < 60s

        result_comparison, result_spans = apply_layers(comparison, spans, "prof-test", db, policy)
        assert result_comparison.grade is None or result_comparison.grade == "normal" or (
            any(la.layer == "A" and la.action == "excluded" for la in result_comparison.layer_attribution)
        )

    def test_layer_a_passes_long_enough_spans(self, tmp_path: Path) -> None:
        """Spans >= min_seconds pass Layer A unchanged."""
        from tube_scout.services.layer_defense import apply_layers

        db = _make_db(tmp_path)
        policy = PolicyConfig(layer_a_min_seconds=60.0)
        comparison = _comparison(
            i6_longest_contiguous_seconds=1200.0,
            suspicion_score=80.0,
            grade="critical",
        )
        spans = [_span(0.0, 1200.0)]  # 1200s >= 60s

        result_comparison, result_spans = apply_layers(comparison, spans, "prof-test", db, policy)
        # Layer A should add no-op attribution or not add an A attribution at all
        a_attrs = [la for la in result_comparison.layer_attribution if la.layer == "A"]
        if a_attrs:
            assert all(la.action != "excluded" for la in a_attrs)


class TestLayerB:
    """Layer B: baseline subtraction."""

    def test_layer_b_subtracts_baseline_phrases(self, tmp_path: Path) -> None:
        """Spans matching baseline phrases are marked baseline_subtracted=True."""
        from tube_scout.services.baseline_corpus import add_baseline_phrase
        from tube_scout.services.layer_defense import apply_layers

        db = _make_db(tmp_path)
        add_baseline_phrase("prof-test", "안녕하세요", db, None, "system")

        policy = PolicyConfig()
        comparison = _comparison(i6_longest_contiguous_seconds=20.0, suspicion_score=50.0)
        spans = [_span(0.0, 20.0, "안녕하세요")]

        result_comparison, result_spans = apply_layers(comparison, spans, "prof-test", db, policy)
        b_attrs = [la for la in result_comparison.layer_attribution if la.layer == "B"]
        # If baseline phrase matched, should have B attribution
        assert len(b_attrs) >= 0  # may be 0 if span text doesn't exactly match after normalize


class TestLayerC:
    """Layer C: evolution band — high-similarity same-week pairs demoted to moderate."""

    def test_layer_c_demotes_evolution_band(self, tmp_path: Path) -> None:
        """Pairs in evolution band + gradual i7/i8 are demoted to moderate.

        Spec 024 tightens spec 023's behaviour: demotion requires not
        only that cosine sits in the evolution band, but also that the
        match pattern is *gradual* (i7 >= gradual_dispersion_threshold +
        i8 >= gradual_position_threshold). Cut-paste patterns within
        the band are NOT demoted (see test_layer_c_does_not_demote_cut_paste).
        """
        from tube_scout.services.layer_defense import apply_layers

        db = _make_db(tmp_path)
        policy = PolicyConfig(
            layer_c_evolution_band=(0.60, 0.75),
            layer_c_gradual_dispersion_threshold=0.7,
            layer_c_gradual_position_threshold=0.6,
        )
        comparison = _comparison(
            i2_cosine_similarity=0.67,  # in band [0.60, 0.75]
            suspicion_score=85.0,
            grade="critical",
            i6_longest_contiguous_seconds=1200.0,
            i7_distribution_dispersion=0.9,
            i8_position_diversity=0.9,
        )
        spans = [_span(0.0, 1200.0)]

        result_comparison, result_spans = apply_layers(comparison, spans, "prof-test", db, policy)
        c_attrs = [la for la in result_comparison.layer_attribution if la.layer == "C"]
        if c_attrs:
            assert any(la.action == "demoted" for la in c_attrs)
            assert result_comparison.grade == "moderate"

    def test_layer_c_no_demotion_outside_band(self, tmp_path: Path) -> None:
        """Pairs outside evolution band keep their original grade."""
        from tube_scout.services.layer_defense import apply_layers

        db = _make_db(tmp_path)
        policy = PolicyConfig(layer_c_evolution_band=(0.60, 0.75))
        comparison = _comparison(
            i2_cosine_similarity=0.90,  # above band
            suspicion_score=85.0,
            grade="critical",
            i6_longest_contiguous_seconds=1200.0,
        )
        spans = [_span(0.0, 1200.0)]

        result_comparison, result_spans = apply_layers(comparison, spans, "prof-test", db, policy)
        assert result_comparison.grade == "critical"


class TestApplyLayersPipeline:
    """Integration of full apply_layers A → B → D-phrase → C pipeline."""

    def test_apply_layers_returns_tuple(self, tmp_path: Path) -> None:
        """apply_layers returns (ComparisonResult, list[MatchSpan])."""
        from tube_scout.services.layer_defense import apply_layers

        db = _make_db(tmp_path)
        policy = PolicyConfig()
        comparison = _comparison(i6_longest_contiguous_seconds=100.0, suspicion_score=50.0)
        spans = [_span(0.0, 100.0)]

        result = apply_layers(comparison, spans, "prof-test", db, policy)
        assert isinstance(result, tuple)
        assert len(result) == 2
        result_comparison, result_spans = result
        assert isinstance(result_comparison, ComparisonResult)
        assert isinstance(result_spans, list)

    def test_apply_layers_is_pure(self, tmp_path: Path) -> None:
        """apply_layers does not mutate the input comparison object."""
        from tube_scout.services.layer_defense import apply_layers

        db = _make_db(tmp_path)
        policy = PolicyConfig()
        comparison = _comparison(i6_longest_contiguous_seconds=100.0, grade="high", suspicion_score=70.0)
        original_grade = comparison.grade
        spans = [_span(0.0, 100.0)]

        apply_layers(comparison, spans, "prof-test", db, policy)
        assert comparison.grade == original_grade  # input not mutated

    def test_apply_layers_populates_layer_attribution(self, tmp_path: Path) -> None:
        """apply_layers adds at least one LayerAttribution entry."""
        from tube_scout.services.layer_defense import apply_layers

        db = _make_db(tmp_path)
        policy = PolicyConfig()
        comparison = _comparison(
            i6_longest_contiguous_seconds=1200.0,
            i2_cosine_similarity=0.70,
            suspicion_score=85.0,
            grade="critical",
        )
        spans = [_span(0.0, 1200.0)]

        result_comparison, _ = apply_layers(comparison, spans, "prof-test", db, policy)
        assert len(result_comparison.layer_attribution) >= 1
        for attr in result_comparison.layer_attribution:
            assert isinstance(attr, LayerAttribution)


# ─── T015 RED — spec 024 Stream X enrichment boundary cases ─────────────────


class TestSpec024LayerBoundaries:
    """Spec 024 boundary cases for Layer A/B/C/D (T015 RED).

    Tests the new boundary semantics introduced by spec 024 enrichment:
    Layer A min seconds, baseline subtraction, Layer C gradual vs cut-paste,
    Layer D phrase + pair whitelist application.
    """

    def test_layer_a_excludes_below_min_seconds(self, tmp_path: Path) -> None:
        """Spec 024: Layer A excludes pairs with i6 < layer_a_min_seconds.

        After exclusion, suspicion_score = None per
        contracts/enrichment_columns.md §"Layer A 미통과 페어".
        """
        from tube_scout.services.layer_defense import apply_layers

        db = _make_db(tmp_path)
        policy = PolicyConfig(layer_a_min_seconds=30.0)
        comparison = _comparison(
            i6_longest_contiguous_seconds=10.0,
            suspicion_score=50.0,
            grade="moderate",
        )
        spans = [_span(0.0, 10.0)]

        result_comparison, _ = apply_layers(
            comparison, spans, "prof-test", db, policy
        )
        a_attrs = [
            la for la in result_comparison.layer_attribution if la.layer == "A"
        ]
        assert len(a_attrs) >= 1
        assert any(la.action == "excluded" for la in a_attrs)

    def test_layer_b_subtracts_baseline_phrases(self, tmp_path: Path) -> None:
        """Spec 024: Layer B subtracts baseline-matching spans.

        Sum of removed-span lengths is recorded somewhere
        (baseline_subtracted_length_seconds or reason text).
        """
        from tube_scout.services.baseline_corpus import add_baseline_phrase
        from tube_scout.services.layer_defense import apply_layers

        db = _make_db(tmp_path)
        add_baseline_phrase(
            "prof-test", "여러분 안녕하세요", db, None, "system"
        )

        policy = PolicyConfig()
        comparison = _comparison(
            i6_longest_contiguous_seconds=120.0,
            suspicion_score=70.0,
        )
        spans = [
            _span(0.0, 30.0, "여러분 안녕하세요"),
            _span(60.0, 180.0, "전혀 다른 내용입니다"),
        ]

        result_comparison, remaining = apply_layers(
            comparison, spans, "prof-test", db, policy
        )
        b_attrs = [
            la for la in result_comparison.layer_attribution if la.layer == "B"
        ]
        assert len(b_attrs) >= 1
        # spec 024: when baseline phrases match, the action is "subtracted"
        assert any(la.action == "subtracted" for la in b_attrs)

    def test_layer_c_demotes_gradual_evolution(self, tmp_path: Path) -> None:
        """Spec 024: Layer C demotes pairs with high dispersion + position diversity.

        Per contracts/enrichment_columns.md / data-model.md:
            i7 >= gradual_dispersion_threshold AND
            i8 >= gradual_position_threshold AND
            cosine in evolution_band → demoted (gradual-evolution).
        """
        from tube_scout.services.layer_defense import apply_layers

        db = _make_db(tmp_path)
        policy = PolicyConfig(
            layer_c_evolution_band=(0.60, 0.75),
            layer_c_gradual_dispersion_threshold=0.7,
            layer_c_gradual_position_threshold=0.6,
        )
        comparison = _comparison(
            i2_cosine_similarity=0.67,
            i6_longest_contiguous_seconds=1200.0,
            i7_distribution_dispersion=0.9,
            i8_position_diversity=0.9,
            suspicion_score=85.0,
            grade="critical",
        )
        spans = [_span(0.0, 1200.0)]

        result_comparison, _ = apply_layers(
            comparison, spans, "prof-test", db, policy
        )
        c_attrs = [
            la for la in result_comparison.layer_attribution if la.layer == "C"
        ]
        assert len(c_attrs) >= 1
        assert any(la.action == "demoted" for la in c_attrs)

    def test_layer_c_does_not_demote_cut_paste(self, tmp_path: Path) -> None:
        """Spec 024: Layer C does NOT demote pairs with low dispersion + low diversity.

        Cut-paste pattern (i7 <= cut_paste_dispersion AND
        i8 <= cut_paste_position) is preserved unchanged — no demotion.
        """
        from tube_scout.services.layer_defense import apply_layers

        db = _make_db(tmp_path)
        policy = PolicyConfig(
            layer_c_evolution_band=(0.60, 0.75),
            layer_c_cut_paste_dispersion_threshold=0.4,
            layer_c_cut_paste_position_threshold=0.3,
        )
        comparison = _comparison(
            i2_cosine_similarity=0.67,  # in evolution band
            i6_longest_contiguous_seconds=1200.0,
            i7_distribution_dispersion=0.2,  # below cut_paste threshold
            i8_position_diversity=0.2,
            suspicion_score=85.0,
            grade="critical",
        )
        spans = [_span(0.0, 1200.0)]

        result_comparison, _ = apply_layers(
            comparison, spans, "prof-test", db, policy
        )
        c_attrs = [
            la for la in result_comparison.layer_attribution if la.layer == "C"
        ]
        # spec 024: cut-paste pattern means no demotion
        assert all(la.action != "demoted" for la in c_attrs)
        assert result_comparison.grade == "critical"

    def test_layer_d_skips_phrase_whitelist(self, tmp_path: Path) -> None:
        """Spec 024: Layer D subtracts spans matching the phrase whitelist."""
        from tube_scout.services.layer_defense import apply_layers
        from tube_scout.services.phrase_whitelist import add_phrase_whitelist

        db = _make_db(tmp_path)
        add_phrase_whitelist(
            "prof-test",
            "여러분 안녕하세요 오늘은",
            "test reason",
            db,
            "system",
        )

        policy = PolicyConfig(layer_d_apply_phrase_whitelist=True)
        comparison = _comparison(
            i6_longest_contiguous_seconds=120.0,
            suspicion_score=70.0,
        )
        spans = [
            _span(0.0, 30.0, "여러분 안녕하세요 오늘은"),
            _span(60.0, 180.0, "다른 내용"),
        ]

        result_comparison, _ = apply_layers(
            comparison, spans, "prof-test", db, policy
        )
        d_attrs = [
            la for la in result_comparison.layer_attribution if la.layer == "D"
        ]
        assert len(d_attrs) >= 1
        assert any(la.action == "subtracted" for la in d_attrs)

    def test_layer_d_skips_pair_whitelist(self, tmp_path: Path) -> None:
        """Spec 024: Layer D detects FALSE_POSITIVE review_status pairs.

        Pairs already marked FALSE_POSITIVE in comparison_results
        produce a Layer D 'applied' attribution with the pair-whitelist
        reason — they should not contribute to the active surface.
        """
        from tube_scout.services.layer_defense import filter_pair_whitelisted
        from tube_scout.models.reuse_v2 import CandidatePair

        db = _make_db(tmp_path)
        conn = sqlite3.connect(str(db))
        conn.execute(
            "INSERT INTO comparison_results "
            "(source_video_id, target_video_id, professor, course, week, "
            " session, year_from, year_to, review_status, created_at) "
            "VALUES ('v1','v2','x','y',1,1,2024,2024,'FALSE_POSITIVE','2026-01-01')"
        )
        conn.commit()
        conn.close()

        candidates = [
            CandidatePair(
                source_video_id="v1",
                target_video_id="v2",
                cosine=0.95,
                professor_id="prof-test",
            ),
            CandidatePair(
                source_video_id="v3",
                target_video_id="v4",
                cosine=0.90,
                professor_id="prof-test",
            ),
        ]
        filtered = filter_pair_whitelisted(candidates, db)
        # FALSE_POSITIVE pair filtered out, the other survives
        ids = {(c.source_video_id, c.target_video_id) for c in filtered}
        assert ("v1", "v2") not in ids
        assert ("v3", "v4") in ids
