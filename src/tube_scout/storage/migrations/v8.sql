-- =================================================================
-- spec 023 closure carry-over — v8 match_spans FK repair migration
--
-- Operator boxes that landed the spec 023 wave BEFORE commit a1fbe59
-- (the "drop + recreate match_spans inside v7.sql" fix) hit the v7
-- idempotent stamp guard on every subsequent invocation. Their
-- ``match_spans`` table therefore keeps the dangling FK that spec 022
-- F13's v6 rename-copy-drop left behind:
--
--   FOREIGN KEY (comparison_id) REFERENCES "_v5_comparison_results"(id)
--
-- The Rust worker's ``INSERT_MATCH_SPAN_SQL`` then fails at prepare
-- time with ``no such table: main._v5_comparison_results`` because
-- v6 already dropped the rename target. No spans are persisted and
-- the spec 023 §R-7 traceability surface stays empty across re-runs.
--
-- Strategy: DROP + CREATE the table unconditionally (the only rows in
-- it on broken boxes are the zero rows the dangling FK refused to
-- accept) so v8 is safe regardless of whether the operator hit the
-- broken-FK state or not. The Python runner stamps
-- ``('spec-023', 'v2')`` after a successful COMMIT.
-- =================================================================

DROP TABLE IF EXISTS match_spans;

CREATE TABLE match_spans (
    comparison_id INTEGER NOT NULL,
    span_index INTEGER NOT NULL,
    start_a_seconds REAL NOT NULL,
    end_a_seconds REAL NOT NULL,
    start_b_seconds REAL NOT NULL,
    end_b_seconds REAL NOT NULL,
    length_seconds REAL NOT NULL,
    matched_text_sample TEXT,
    baseline_subtracted INTEGER NOT NULL DEFAULT 0,
    whitelisted INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (comparison_id, span_index),
    FOREIGN KEY (comparison_id) REFERENCES comparison_results(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_span_cmp ON match_spans(comparison_id);

-- Ensure the authoritative ``_schema_version`` table exists so the
-- Python runner's stamp INSERT cannot trip on a fresh DB that never
-- ran an earlier migration. Spec 020 F-5 mandates the single-column
-- PK ``spec`` form, so v8 stamps under a NEW spec key ``spec-023b``
-- (mirroring spec 022 F13's ``spec-022`` precedent for adding a v2
-- behaviour without colliding on the v7 ``spec-023`` PK).
CREATE TABLE IF NOT EXISTS _schema_version (
    spec       TEXT PRIMARY KEY,
    version    TEXT NOT NULL,
    applied_at TEXT NOT NULL
);
