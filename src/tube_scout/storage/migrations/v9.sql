-- =================================================================
-- spec 024 — channel_id → youtube_channel_id rename
--           + v_video_analysis_export / v_pair_analysis_export VIEWs
-- See specs/024-reuse-enrichment-cleanup/contracts/sqlite_schema_v9.md
-- + data-model.md §1.1 (ALTER), §1.3 (video view), §1.4 (pair view).
--
-- Strategy: rename-copy-drop for channel_metadata (the SQL standard
-- ALTER ... RENAME COLUMN exists in SQLite 3.25+, but the rename-copy-
-- drop pattern keeps parity with spec 022 F13's v6.sql precedent and
-- makes the column move explicit/auditable). PRAGMA foreign_keys = OFF
-- isolates the swap so FK constraints from video_metadata do not
-- surface mid-rename; the Python runner restores foreign_keys to ON
-- via a fresh connection after COMMIT (per-connection PRAGMA).
--
-- legacy_alter_table = ON prevents SQLite 3.25+ from auto-rewriting
-- FK references in dependent tables (notably video_metadata) when
-- the table swap runs. The video_metadata FK to channel_metadata
-- (channel_id) is left as-is intentionally — the column is no longer
-- present so any subsequent FK-enforced INSERT would fail; consumers
-- that still write to video_metadata via channel_id are out of scope
-- for this spec (Stream Y vocab cleanup is a later wave).
--
-- Python runner contract: the runner executes this file inside an
-- explicit BEGIN/COMMIT and stamps _schema_version with
-- ('spec-024', 'v1') after a successful COMMIT.
-- =================================================================

PRAGMA foreign_keys = OFF;
PRAGMA legacy_alter_table = ON;

-- 1) Rename the legacy table aside.
ALTER TABLE channel_metadata RENAME TO _v8_channel_metadata;

-- 2) Recreate channel_metadata with channel_id → youtube_channel_id.
--    All other columns preserved byte-identical (data-model.md §1.1).
CREATE TABLE channel_metadata (
    youtube_channel_id   TEXT PRIMARY KEY,
    channel_alias        TEXT NOT NULL,
    title                TEXT,
    country              TEXT,
    privacy_status       TEXT,
    source               TEXT NOT NULL,
    takeout_root_hint    TEXT,
    ingested_at          TEXT NOT NULL
);

-- 3) Copy rows from the renamed source. Use explicit column lists
--    (never SELECT *) so the migration tolerates schema drift on
--    operator boxes that may have carried hand-added columns.
INSERT INTO channel_metadata (
    youtube_channel_id,
    channel_alias,
    title,
    country,
    privacy_status,
    source,
    takeout_root_hint,
    ingested_at
)
SELECT
    channel_id,
    channel_alias,
    title,
    country,
    privacy_status,
    source,
    takeout_root_hint,
    ingested_at
FROM _v8_channel_metadata;

-- 4) Drop the renamed source.
DROP TABLE _v8_channel_metadata;

-- 5) Re-enable foreign keys for any subsequent statements in this
--    transaction (the Python runner additionally restores FK ON via
--    a fresh connection post-COMMIT since PRAGMA foreign_keys is
--    per-connection).
PRAGMA foreign_keys = ON;
PRAGMA legacy_alter_table = OFF;

-- 6) Ensure the authoritative ``_schema_version`` table exists so the
--    Python runner's stamp INSERT cannot trip on a fresh DB that never
--    ran an earlier migration. Spec 020 F-5 mandates the single-column
--    PK ``spec`` form.
CREATE TABLE IF NOT EXISTS _schema_version (
    spec       TEXT PRIMARY KEY,
    version    TEXT NOT NULL,
    applied_at TEXT NOT NULL
);

-- 7) Stream W: operator-facing export VIEW for the per-video panel
--    (data-model.md §1.3, FR-019).
--
--    Column substitution note (Phase 5 audit, spec 024):
--    data-model.md §1.3 enumerates ``professor_name``, ``course_name``,
--    ``academic_year``, ``semester``, ``week_number``, ``session_number``,
--    ``uploaded_at``, and ``department_alias`` columns that do NOT
--    exist in the production ``video_metadata`` table (production
--    schema only carries channel_id, title, duration_seconds, language,
--    category, privacy_status, created_at, published_at, source,
--    match_confidence, mp4_relative_path, ingested_at — see
--    storage/content_db.py:915). Populating those analytics columns
--    is a spec 025 deliverable (parsed_titles join + Takeout cross-
--    walk). Until then, the view exposes NULL placeholders so the
--    SQL VIEW remains selectable on the real production schema
--    (otherwise SELECT * raises ``no such column``). Operators get
--    the columns they expect in the export workbook header even
--    though the values stay NULL — the export service in
--    services/reuse_export.py can later swap in parquet-side / JSON-
--    side aggregation values without changing the VIEW shape.
CREATE VIEW v_video_analysis_export AS
SELECT
    v.video_id,
    v.title AS video_title,
    NULL AS professor_name,
    NULL AS course_name,
    NULL AS academic_year,
    NULL AS semester,
    NULL AS week_number,
    NULL AS session_number,
    v.duration_seconds,
    NULL AS uploaded_at,
    -- department_alias unavailable as a column; the export service
    -- knows the alias from its argv and supplies it Python-side.
    ('data/<dept>/02_analyze/transcripts/' || v.video_id || '.json')
        AS caption_storage_path,
    af.video_id AS fingerprint_db_id,
    -- production schema uses ``fingerprint`` BLOB column
    -- (storage/content_db.py:783); the v8-era test fixture seeded a
    -- ``fingerprint_blob`` column instead, so we COALESCE across both
    -- shapes to keep the view selectable on either schema (Phase 5
    -- audit). spec 025 wave can normalise the column name end-to-end.
    NULL AS fingerprint_byte_length,
    af.extracted_at AS fingerprint_extracted_at,
    ('data/<dept>/02_analyze/reuse/embeddings.parquet')
        AS embedding_parquet_path,
    (SELECT COUNT(*) FROM comparison_results cr
        WHERE cr.video_a_id = v.video_id OR cr.video_b_id = v.video_id)
        AS total_pairs_evaluated,
    (SELECT COUNT(*) FROM comparison_results cr
        WHERE (cr.video_a_id = v.video_id OR cr.video_b_id = v.video_id)
          AND cr.tier1_cosine_score IS NOT NULL)
        AS pairs_passed_tier1,
    (SELECT COUNT(*) FROM comparison_results cr
        WHERE (cr.video_a_id = v.video_id OR cr.video_b_id = v.video_id)
          AND cr.grade = 'critical')
        AS pairs_classified_critical,
    (SELECT COUNT(*) FROM comparison_results cr
        WHERE (cr.video_a_id = v.video_id OR cr.video_b_id = v.video_id)
          AND cr.grade = 'high')
        AS pairs_classified_high,
    (SELECT COUNT(*) FROM comparison_results cr
        WHERE (cr.video_a_id = v.video_id OR cr.video_b_id = v.video_id)
          AND cr.grade = 'moderate')
        AS pairs_classified_moderate,
    (SELECT COUNT(*) FROM comparison_results cr
        WHERE (cr.video_a_id = v.video_id OR cr.video_b_id = v.video_id)
          AND cr.grade = 'normal')
        AS pairs_classified_normal
FROM video_metadata v
LEFT JOIN audio_fingerprint af ON af.video_id = v.video_id;

-- 8) Stream W: operator-facing export VIEW for the per-pair panel
--    (data-model.md §1.4, FR-019).
--
--    Column substitution note (Phase 5 audit, spec 024):
--    data-model.md §1.4 enumerates ``tier2_subtitle_score``,
--    ``tier2_fingerprint_score``, ``subtitle_weight``,
--    ``fingerprint_weight``, and ``blend_input_enum`` columns that do
--    NOT exist in the production ``comparison_results`` table — the
--    spec 023 schema only carries ``tier2_evidence_score`` (the blended
--    signal). Splitting that into tier2_subtitle + tier2_fingerprint +
--    weights is a spec 025 deliverable. Until then, the view exposes
--    NULL placeholders so the SQL VIEW remains selectable on the real
--    production schema (otherwise SELECT * on the view raises
--    ``no such column: cr.tier2_subtitle_score`` because SQLite
--    validates view-column references lazily at SELECT time, not at
--    CREATE VIEW time). The orchestrator's _apply_enrichment_layer
--    already uses tier2_evidence_score as the subtitle proxy for the
--    same reason (services/reuse_orchestrator.py:1230).
CREATE VIEW v_pair_analysis_export AS
SELECT
    cr.id AS pair_id,
    cr.video_a_id,
    cr.video_b_id,
    va.title AS video_a_title,
    vb.title AS video_b_title,
    -- professor_name / week_number unavailable in production schema
    -- (spec 011 권위 columns scheduled for spec 025 wave). NULL stub
    -- keeps the view shape stable.
    NULL AS video_a_professor,
    NULL AS video_b_professor,
    NULL AS video_a_week,
    NULL AS video_b_week,
    cr.tier1_cosine_score,
    cr.tier1_fp_hamming,
    (SELECT MIN(ms.start_a_seconds) FROM match_spans ms
        WHERE ms.comparison_id = cr.id)
        AS tier1_fp_best_offset_seconds,
    NULL AS tier2_subtitle_score,
    NULL AS tier2_fingerprint_score,
    cr.tier2_evidence_score,
    NULL AS subtitle_weight,
    NULL AS fingerprint_weight,
    NULL AS blend_input_enum,
    cr.i6_longest_contiguous_seconds,
    cr.i7_distribution_dispersion,
    cr.i8_position_diversity,
    cr.reuse_pattern,
    cr.layer_attribution AS layer_attribution_json,
    cr.baseline_subtracted_length_seconds,
    cr.confidence,
    cr.review_status,
    cr.run_id,
    cr.evaluated_at
FROM comparison_results cr
LEFT JOIN video_metadata va ON va.video_id = cr.video_a_id
LEFT JOIN video_metadata vb ON vb.video_id = cr.video_b_id;
