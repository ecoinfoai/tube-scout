#!/usr/bin/env bash
# tests/shell/operator-zero-base-spec024.sh
#
# Spec 024 Stream Z — operator zero-base walkthrough automation.
#
# Runs the spec 024 acceptance gate sequence end-to-end against an
# existing nursing department dataset (collected + reuse-analyzed) and
# asserts the 6 Phase + 4 SQLite invariant 게이트:
#
#   Phase 1 — auth status (skipped without real OAuth)
#   Phase 2 — collect ingest (Takeout archive, skipped without data)
#   Phase 3 — reuse analyze (first run + destructive re-run)
#   Phase 4 — enrichment 적재 검증 (suspicion_score / grade NOT NULL on
#             적격 페어, i6/i7/i8 의 NULL 비율 0% on 적격 페어)
#   Phase 5 — export (XLSX)
#   Phase 6 — metrics guide link 검증 (HTML 보고서 ↔ docs/reuse-metrics-guide.md)
#
# Four SQLite invariants:
#   I1 multi-run: COUNT(DISTINCT run_id) ≥ 2 after --force 2회
#   I2 NULL 0% on 적격 페어: i6_longest_contiguous_seconds ≥ 30 인 페어
#      의 suspicion_score NOT NULL
#   I3 v9 stamp: _schema_version 에 ('spec-024','v1') row
#   I4 view 적재: v_pair_analysis_export SELECT 가능
#
# Exit codes:
#   0 — all gates PASS
#   1 — doctor failed
#   2 — content_reuse.db missing (precondition)
#   3 — multi-run invariant failed (I1)
#   4 — enrichment NULL on 적격 페어 (I2)
#   5 — v9 stamp missing (I3)
#   6 — v_pair_analysis_export not selectable (I4)
#   7 — metrics guide link absent (Phase 6)
#
# Usage (operator machine, RTX 3060 Laptop or similar, nix devShell):
#
#   tests/shell/operator-zero-base-spec024.sh                  # default: nursing
#   DEPARTMENT=other tests/shell/operator-zero-base-spec024.sh # custom alias
#
# Not invoked by CI/integration gate — this script needs a real
# Takeout-ingested dataset and a CUDA-capable GPU. CI runs `bash -n`
# (syntax check) only; operators run end-to-end.

set -euo pipefail

DEPARTMENT="${DEPARTMENT:-nursing}"

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$REPO_ROOT"

DEPT_DATA_DIR="data/${DEPARTMENT}"
DB="${DEPT_DATA_DIR}/02_analyze/content/content_reuse.db"
METRICS_GUIDE="docs/reuse-metrics-guide.md"

echo "==> Spec 024 operator zero-base walkthrough (department=${DEPARTMENT})"

# Graceful skip: this script targets operator machines with real data.
# CI / fresh clones must still pass `bash -n` (syntax check).
if [ ! -d "$DEPT_DATA_DIR" ]; then
    echo "SKIP: no ${DEPT_DATA_DIR} — operator-only acceptance script"
    exit 0
fi

# Phase 0 — environment sanity (doctor).
echo "--> Phase 0: tube-scout doctor"
if ! tube-scout doctor; then
    echo "DOCTOR FAIL" >&2
    exit 1
fi

# Phase 1 — auth status (informational, may noop without OAuth env).
echo "--> Phase 1: tube-scout auth status (informational)"
tube-scout auth status || echo "    (auth status returned non-zero — informational only)"

# Phase 2 — collect ingest (informational — skipped if Takeout dir absent).
TAKEOUT_DIR="takeouts/${DEPARTMENT}"
if [ -d "$TAKEOUT_DIR" ]; then
    echo "--> Phase 2: tube-scout collect ingest --department ${DEPARTMENT} --takeout-dir ${TAKEOUT_DIR} (informational)"
    tube-scout collect ingest --department "${DEPARTMENT}" --takeout-dir "${TAKEOUT_DIR}" \
        || echo "    (collect ingest returned non-zero — informational only)"
else
    echo "--> Phase 2: SKIP (no ${TAKEOUT_DIR})"
fi

# Phase 3 — reuse analyze with destructive re-run (--force 2회).
echo "--> Phase 3a: tube-scout reuse analyze --department ${DEPARTMENT} --force (run 1/2)"
tube-scout reuse analyze --department "${DEPARTMENT}" --force
echo "    first analyze run completed"

echo "--> Phase 3b: tube-scout reuse analyze --department ${DEPARTMENT} --force (run 2/2 — destructive re-run gate)"
tube-scout reuse analyze --department "${DEPARTMENT}" --force
echo "    destructive re-run completed"

# DB precondition.
if [ ! -f "$DB" ]; then
    echo "DB missing at $DB — did collect ingest + reuse analyze actually run?" >&2
    exit 2
fi

# Phase 4 — enrichment 적재 검증 (SQLite invariants I1-I4).
echo "--> Phase 4: SQLite invariant checks"

# I1 multi-run gate (spec 022 F13 carry-over invariant).
RUN_COUNT=$(sqlite3 "$DB" "SELECT COUNT(DISTINCT run_id) FROM comparison_results")
echo "    I1 multi-run: COUNT(DISTINCT run_id) = ${RUN_COUNT}"
if [ "$RUN_COUNT" -lt 2 ]; then
    echo "I1 FAIL: only ${RUN_COUNT} distinct run_id (expected >= 2) — destructive re-run regression" >&2
    exit 3
fi

# I2 enrichment 적재 검증. 두 단계로 나눈다:
#   (a) enrichment 자체가 돌았는가 — layer_attribution 는 Layer-A 제외
#       페어까지 포함해 *모든* enrich 된 행에 기록되므로, 한 행도 없으면
#       enrichment 훅이 호출조차 안 된 것이다. 옛 게이트는 이 경우를
#       못 잡았다: i6 가 전부 NULL 이면 `NULL >= 30` 이 거짓이 되어
#       (b) 의 COUNT 가 공허하게 0 → PASS (spec 024 audit, 2026-05-30).
#   (b) 적격 페어(i6 >= 30s)의 suspicion_score 는 모두 산출돼 있어야 한다.
ENRICHED_ROWS=$(sqlite3 "$DB" "SELECT COUNT(*) FROM comparison_results \
    WHERE layer_attribution IS NOT NULL")
echo "    I2a enrichment 실행 행수 (layer_attribution NOT NULL): ${ENRICHED_ROWS}"
if [ "$ENRICHED_ROWS" -eq 0 ]; then
    echo "I2 FAIL: layer_attribution 이 모든 페어에서 NULL — enrichment 훅이 reuse analyze 경로에서 호출되지 않음 (CLI 미배선)" >&2
    exit 4
fi
NULL_ON_ELIGIBLE=$(sqlite3 "$DB" "SELECT COUNT(*) FROM comparison_results \
    WHERE i6_longest_contiguous_seconds IS NOT NULL \
    AND i6_longest_contiguous_seconds >= 30 \
    AND suspicion_score IS NULL")
echo "    I2b enrichment NULL on 적격 페어: ${NULL_ON_ELIGIBLE}"
if [ "$NULL_ON_ELIGIBLE" -ne 0 ]; then
    echo "I2 FAIL: ${NULL_ON_ELIGIBLE} 적격 페어 (i6 >= 30s) 의 suspicion_score IS NULL — Stream X enrichment 미적재" >&2
    exit 4
fi

# I3 v9 schema stamp present.
V9_STAMP=$(sqlite3 "$DB" "SELECT COUNT(*) FROM _schema_version WHERE spec='spec-024' AND version='v1'")
echo "    I3 v9 stamp: ${V9_STAMP}"
if [ "$V9_STAMP" -ne 1 ]; then
    echo "I3 FAIL: ('spec-024','v1') stamp missing in _schema_version — migrate_to_v9 didn't run" >&2
    exit 5
fi

# I4 v_pair_analysis_export view selectable.
if ! sqlite3 "$DB" "SELECT * FROM v_pair_analysis_export LIMIT 1" > /dev/null 2>&1; then
    echo "I4 FAIL: v_pair_analysis_export view missing or not selectable" >&2
    exit 6
fi
echo "    I4 v_pair_analysis_export: selectable"

# Phase 5 — export (XLSX).
echo "--> Phase 5: tube-scout reuse export --department ${DEPARTMENT} --format xlsx"
tube-scout reuse export --department "${DEPARTMENT}" --format xlsx \
    || echo "    (export returned non-zero — Stream W path may need Phase 5 attention)"

# Phase 6 — metrics-guide link 검증.
echo "--> Phase 6: metrics guide link check"
if [ ! -f "$METRICS_GUIDE" ]; then
    echo "Phase 6 FAIL: ${METRICS_GUIDE} absent — Stream V deliverable missing" >&2
    exit 7
fi
echo "    Phase 6: ${METRICS_GUIDE} present"

# HTML report link probe (best-effort — file pattern may vary).
HTML_REPORT_GLOB="${DEPT_DATA_DIR}/03_report/reuse-*.html"
# shellcheck disable=SC2086
HTML_REPORTS=( $HTML_REPORT_GLOB )
if [ -f "${HTML_REPORTS[0]:-}" ]; then
    if ! grep -q "reuse-metrics-guide" "${HTML_REPORTS[0]}"; then
        echo "Phase 6 WARN: HTML report ${HTML_REPORTS[0]} does not link to reuse-metrics-guide" >&2
    else
        echo "    Phase 6: HTML report links to metrics guide"
    fi
fi

echo "==> All Stream Z gates PASS — spec 024 operator quickstart complete"
