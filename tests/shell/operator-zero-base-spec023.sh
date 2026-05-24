#!/usr/bin/env bash
# tests/shell/operator-zero-base-spec023.sh
#
# Spec 023 Stream D — operator zero-base walkthrough automation.
#
# Runs the spec 023 acceptance gate sequence end-to-end against an
# existing nursing 10-video dataset and asserts the four destructive-re-run
# + traceability invariants:
#
#   1) confidence='high' count stays bounded (false-positive ceiling)
#   2) match_spans table actually populated (B-1 boundary trust)
#   3) reuse_runs has >= 2 distinct run_id rows (F13 multi-run gate)
#   4) reuse_runs.threshold_distribution_json non-null on every row
#
# Exit codes:
#   0 — all gates PASS
#   1 — doctor failed
#   2 — content_reuse.db missing (precondition not satisfied)
#   3 — high-confidence count over ceiling
#   4 — match_spans empty (traceability regression)
#   5 — only 1 run (destructive re-run regression — F13 protection broken)
#   6 — threshold_distribution_json has NULL rows (meta enrichment broken)
#
# Usage (operator machine, RTX 3060 Laptop or similar, nix devShell):
#
#   tests/shell/operator-zero-base-spec023.sh                  # default: nursing
#   DEPARTMENT=other tests/shell/operator-zero-base-spec023.sh # custom alias
#
# Not invoked by `tests/shell/rust_tests.sh` — this script needs a real
# Takeout-ingested 10-video dataset and a CUDA-capable GPU. CI/integration
# gate runs `bash -n` (syntax check only); operator runs end-to-end.

set -euo pipefail

DEPARTMENT="${DEPARTMENT:-nursing}"
HIGH_CONFIDENCE_CEILING="${HIGH_CONFIDENCE_CEILING:-5}"

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$REPO_ROOT"

DB="data/${DEPARTMENT}/02_analyze/content/content_reuse.db"

echo "==> Spec 023 operator zero-base walkthrough (department=${DEPARTMENT})"

# Step 0 — environment sanity.
echo "--> tube-scout doctor"
if ! tube-scout doctor; then
    echo "DOCTOR FAIL" >&2
    exit 1
fi

# Step 1 — first analyze run (forced — destructive re-create).
echo "--> tube-scout reuse analyze --department ${DEPARTMENT} --force (run 1/2)"
tube-scout reuse analyze --department "${DEPARTMENT}" --force
echo "    first analyze run completed"

# Step 2 — destructive re-run (F13 gate — same dataset, --force again).
echo "--> tube-scout reuse analyze --department ${DEPARTMENT} --force (run 2/2)"
tube-scout reuse analyze --department "${DEPARTMENT}" --force
echo "    destructive re-run completed"

# Step 3 — SQLite assertions.
if [ ! -f "$DB" ]; then
    echo "DB missing at $DB — did collect ingest run?" >&2
    exit 2
fi

# Algorithm-trust gates target the *latest* run, not the cross-run
# accumulator. comparison_results carries rows from every prior --force
# invocation (the F13 multi-run contract); a cross-run COUNT would
# falsely flag a regression whenever a legacy run produced a high-confidence
# row, even after the spec 023 AND-policy reclassifies the latest pass.
LATEST_RUN_ID=$(sqlite3 "$DB" "SELECT run_id FROM reuse_runs ORDER BY started_at DESC LIMIT 1")
if [ -z "$LATEST_RUN_ID" ]; then
    echo "reuse_runs is empty — analyze never produced a run row" >&2
    exit 2
fi

HIGH_COUNT=$(sqlite3 "$DB" "SELECT COUNT(*) FROM comparison_results WHERE confidence='high' AND run_id='$LATEST_RUN_ID'")
MATCH_SPANS_COUNT=$(sqlite3 "$DB" "SELECT COUNT(*) FROM match_spans")
RUN_COUNT=$(sqlite3 "$DB" "SELECT COUNT(DISTINCT run_id) FROM comparison_results")
# Gate D — meta enrichment targets spec 023 runs only. Legacy spec-022
# era rows pre-date the threshold_distribution_json column (added by
# the v7 ALTER with NULL default) and are expected to stay NULL on
# operator boxes that landed the wave incrementally. We assert the
# *latest two* runs (which the destructive re-run loop above just
# produced) carry the meta payload.
TDJ_NULL=$(sqlite3 "$DB" "SELECT COUNT(*) FROM (
    SELECT run_id, threshold_distribution_json FROM reuse_runs
    ORDER BY started_at DESC LIMIT 2
) WHERE threshold_distribution_json IS NULL")

echo "--> assertions: latest_run=${LATEST_RUN_ID} high_count=${HIGH_COUNT} match_spans=${MATCH_SPANS_COUNT} runs=${RUN_COUNT} tdj_null=${TDJ_NULL}"

# Gate A — Algorithm trust: high confidence pairs must be bounded.
if [ "$HIGH_COUNT" -gt "$HIGH_CONFIDENCE_CEILING" ]; then
    echo "HIGH-confidence pair count ${HIGH_COUNT} exceeds ceiling ${HIGH_CONFIDENCE_CEILING} — false-positive regression" >&2
    exit 3
fi

# Gate B — match_spans trust: spec 011 권위 INSERT must produce rows.
if [ "$MATCH_SPANS_COUNT" -eq 0 ]; then
    echo "match_spans table empty — Rust worker INSERT (B-1) regression" >&2
    exit 4
fi

# Gate C — destructive re-run gate (F13 multi-run insert must work).
if [ "$RUN_COUNT" -lt 2 ]; then
    echo "Only ${RUN_COUNT} distinct run_id in comparison_results (expected >= 2) — F13 destructive re-run regression" >&2
    exit 5
fi

# Gate D — meta enrichment: every run has threshold percentile JSON.
if [ "$TDJ_NULL" -ne 0 ]; then
    echo "${TDJ_NULL} reuse_runs rows have NULL threshold_distribution_json — meta enrichment regression" >&2
    exit 6
fi

echo "==> All Stream D gates PASS"
