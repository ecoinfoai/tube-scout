-- =================================================================
-- spec 022 F13 — comparison_results legacy UNIQUE removal (2026-05-23)
-- See specs/022-runtime-stability-vocab-cleanup for root-cause
-- analysis (F13: second --force run collides with legacy table-level
-- UNIQUE(source_video_id, target_video_id) — unhandled IntegrityError
-- → run status='failed').
--
-- Strategy: rename-copy-drop (SQLite cannot DROP CONSTRAINT in place).
-- PRAGMA foreign_keys = OFF is required because match_spans.comparison_id
-- references comparison_results(id); with FK ON the RENAME would error.
-- All indexes are recreated explicitly after the swap.
--
-- Python runner contract: the runner executes this file inside an
-- explicit BEGIN/COMMIT and stamps _schema_version with
-- ('spec-022', 'v1') after a successful COMMIT.
-- =================================================================

PRAGMA foreign_keys = OFF;

-- legacy_alter_table = ON prevents SQLite 3.25+ from auto-rewriting FK
-- references in OTHER tables (notably match_spans) when the rename below
-- runs. Without it, match_spans.FOREIGN KEY clauses are silently
-- rewritten to ``REFERENCES _v5_comparison_results(...)`` which becomes
-- a dangling FK as soon as we drop _v5_comparison_results — the Rust
-- worker's INSERT_MATCH_SPAN_SQL then fails at prepare time with
-- ``no such table: main._v5_comparison_results``. See spec 023 closure
-- carry-over for the production reproducer.
PRAGMA legacy_alter_table = ON;

-- 1) Rename the current table so data is preserved during the swap.
ALTER TABLE comparison_results RENAME TO _v5_comparison_results;

-- 2) Recreate the table WITHOUT the legacy UNIQUE constraint.
CREATE TABLE comparison_results (
    id                                INTEGER PRIMARY KEY AUTOINCREMENT,
    source_video_id                   TEXT NOT NULL,
    target_video_id                   TEXT NOT NULL,
    professor                         TEXT,
    course                            TEXT,
    week                              INTEGER,
    session                           INTEGER,
    year_from                         INTEGER,
    year_to                           INTEGER,
    i1_hash_match                     INTEGER NOT NULL DEFAULT 0,
    i2_cosine_similarity              REAL,
    i3_change_rate                    REAL,
    i4_new_term_count                 INTEGER,
    i5_duration_diff_seconds          REAL,
    suspicion_score                   REAL,
    grade                             TEXT,
    review_status                     TEXT NOT NULL DEFAULT 'UNREVIEWED',
    reviewed_at                       TEXT,
    reviewed_by                       TEXT,
    created_at                        TEXT NOT NULL,
    matching_mode                     TEXT NOT NULL DEFAULT 'M-default',
    professor_id                      TEXT,
    i6_longest_contiguous_seconds     REAL,
    i7_distribution_dispersion        REAL,
    i8_position_diversity             REAL,
    reuse_pattern                     TEXT,
    layer_attribution                 TEXT,
    baseline_subtracted_length_seconds REAL,
    pre_subtraction_i2                REAL,
    pre_subtraction_i6                REAL,
    audio_fp_hamming                  INTEGER,
    audio_fp_best_offset              REAL,
    audio_fp_overlap_seconds          REAL,
    source_type_pair                  TEXT,
    video_a_id                        TEXT,
    video_b_id                        TEXT,
    run_id                            TEXT REFERENCES reuse_runs(run_id),
    tier1_cosine_score                REAL,
    tier1_fp_hamming                  INTEGER,
    tier2_evidence_score              REAL,
    span_info_json                    TEXT,
    confidence                        TEXT,
    evaluated_at                      TEXT
);

-- 3) Copy all rows with an explicit column list (never SELECT *).
INSERT INTO comparison_results (
    id,
    source_video_id,
    target_video_id,
    professor,
    course,
    week,
    session,
    year_from,
    year_to,
    i1_hash_match,
    i2_cosine_similarity,
    i3_change_rate,
    i4_new_term_count,
    i5_duration_diff_seconds,
    suspicion_score,
    grade,
    review_status,
    reviewed_at,
    reviewed_by,
    created_at,
    matching_mode,
    professor_id,
    i6_longest_contiguous_seconds,
    i7_distribution_dispersion,
    i8_position_diversity,
    reuse_pattern,
    layer_attribution,
    baseline_subtracted_length_seconds,
    pre_subtraction_i2,
    pre_subtraction_i6,
    audio_fp_hamming,
    audio_fp_best_offset,
    audio_fp_overlap_seconds,
    source_type_pair,
    video_a_id,
    video_b_id,
    run_id,
    tier1_cosine_score,
    tier1_fp_hamming,
    tier2_evidence_score,
    span_info_json,
    confidence,
    evaluated_at
)
SELECT
    id,
    source_video_id,
    target_video_id,
    professor,
    course,
    week,
    session,
    year_from,
    year_to,
    i1_hash_match,
    i2_cosine_similarity,
    i3_change_rate,
    i4_new_term_count,
    i5_duration_diff_seconds,
    suspicion_score,
    grade,
    review_status,
    reviewed_at,
    reviewed_by,
    created_at,
    matching_mode,
    professor_id,
    i6_longest_contiguous_seconds,
    i7_distribution_dispersion,
    i8_position_diversity,
    reuse_pattern,
    layer_attribution,
    baseline_subtracted_length_seconds,
    pre_subtraction_i2,
    pre_subtraction_i6,
    audio_fp_hamming,
    audio_fp_best_offset,
    audio_fp_overlap_seconds,
    source_type_pair,
    video_a_id,
    video_b_id,
    run_id,
    tier1_cosine_score,
    tier1_fp_hamming,
    tier2_evidence_score,
    span_info_json,
    confidence,
    evaluated_at
FROM _v5_comparison_results;

-- 4) Drop the renamed original.
DROP TABLE _v5_comparison_results;

-- 5) Re-enable foreign keys.
PRAGMA foreign_keys = ON;

-- 6) Ensure the authoritative ``_schema_version`` table exists so the
--    Python runner's stamp INSERT cannot trip on a fresh DB that never
--    ran an earlier migration (Important Issue 1 boundary tightening).
--    Spec 020 F-5 mandates the single-column-PK ``spec`` form.
CREATE TABLE IF NOT EXISTS _schema_version (
    spec       TEXT PRIMARY KEY,
    version    TEXT NOT NULL,
    applied_at TEXT NOT NULL
);

-- 7) Recreate all indexes that existed on comparison_results.
CREATE INDEX IF NOT EXISTS idx_cr_grade
    ON comparison_results(grade);

CREATE INDEX IF NOT EXISTS idx_cr_review
    ON comparison_results(review_status);

CREATE INDEX IF NOT EXISTS idx_cr_mode
    ON comparison_results(matching_mode);

CREATE INDEX IF NOT EXISTS idx_cr_prof
    ON comparison_results(professor_id);

CREATE INDEX IF NOT EXISTS idx_cr_pattern
    ON comparison_results(reuse_pattern);

CREATE INDEX IF NOT EXISTS idx_comparison_results_run_confidence
    ON comparison_results(run_id, confidence, tier2_evidence_score DESC);

CREATE UNIQUE INDEX IF NOT EXISTS idx_comparison_results_unique_pair_per_run
    ON comparison_results(run_id, video_a_id, video_b_id);
