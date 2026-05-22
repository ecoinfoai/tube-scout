#!/usr/bin/env bash
# Reproducible zero-base integration gate for tube-scout (spec 020 T045).
#
# Invokes quickstart.md §0 STEP 1-6 byte-for-byte against a single
# department alias and writes both a JSON-lines log AND a Markdown
# report ("Integration Gate Report") into --report-dir. Quickstart.md
# is the authoritative source for the STEP commands — if you change
# one of them here you MUST change it there in the same PR (FR-017).
#
# Exit codes:
#   0  every precondition + STEP passed.
#   2  one or more preconditions failed (departments.json / token /
#      takeout missing).
#   3  a STEP returned non-zero. The Markdown report is still written
#      so the operator can diagnose post hoc.
#
# Usage:
#   ./scripts/integration-gate.sh --department <alias> \
#       [--takeout-dir <path>] [--report-dir reports/] \
#       [--operator-review "<text>"]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

DEPARTMENT=""
REPORT_DIR="${REPO_ROOT}/reports"
OPERATOR_REVIEW=""
TAKEOUT_DIR=""

usage() {
    cat <<'USAGE' >&2
usage: integration-gate.sh --department <alias> [--takeout-dir <path>]
                           [--report-dir <dir>] [--operator-review "<text>"]

Runs the spec 020 zero-base gate (quickstart.md §0 STEP 1-6) for a
single department alias and writes a reproducibility report under
--report-dir (default: <repo>/reports).

--takeout-dir is the decompressed Google Takeout root directory that
STEP 2 passes to `tube-scout collect ingest`. Defaults to
takeouts/<alias>/ if omitted.
USAGE
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --department)
            DEPARTMENT="${2:?--department requires an alias}"
            shift 2
            ;;
        --takeout-dir)
            TAKEOUT_DIR="${2:?--takeout-dir requires a path}"
            shift 2
            ;;
        --report-dir)
            REPORT_DIR="${2:?--report-dir requires a path}"
            shift 2
            ;;
        --operator-review)
            OPERATOR_REVIEW="${2:-}"
            shift 2
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            echo "ERROR: unknown argument: $1" >&2
            usage
            exit 2
            ;;
    esac
done

if [[ -z "${DEPARTMENT}" ]]; then
    echo "ERROR: --department <alias> is required" >&2
    usage
    exit 2
fi

# Default the decompressed takeout root from the alias if the operator
# did not pass --takeout-dir explicitly. The production CLI
# (`tube-scout collect ingest`) takes the decompressed root, not the
# archive — operators decompress takeouts/<alias>.zip|tgz to
# takeouts/<alias>/ before running the gate.
TAKEOUT_DIR="${TAKEOUT_DIR:-takeouts/${DEPARTMENT}/}"

mkdir -p "${REPORT_DIR}"

CONFIG_DIR="${TUBE_SCOUT_CONFIG_DIR:-$HOME/.config/tube-scout}"
TOKENS_DIR="${TUBE_SCOUT_TOKENS_DIR:-${CONFIG_DIR}/tokens}"

DEPARTMENTS_FILE="${CONFIG_DIR}/departments.json"
TOKEN_FILE="${TOKENS_DIR}/${DEPARTMENT}.json"
TAKEOUT_ZIP="takeouts/${DEPARTMENT}.zip"
TAKEOUT_TGZ="takeouts/${DEPARTMENT}.tgz"

# ----- Precondition probe (R-5) -----
precheck_registry=false
precheck_token=false
precheck_takeout=false

if [[ -f "${DEPARTMENTS_FILE}" ]]; then
    # Confirm the alias is in fact registered (R-5 a). Values are passed
    # via argv (not interpolated into source) so an alias / path that
    # contains a quote can never break Python parsing or inject code.
    if python3 - "${DEPARTMENTS_FILE}" "${DEPARTMENT}" <<'PY' 2>/dev/null
import json, sys
departments_file, alias = sys.argv[1], sys.argv[2]
with open(departments_file, encoding="utf-8") as fh:
    data = json.load(fh)
rows = data["departments"] if isinstance(data, dict) and "departments" in data else data
aliases = [r["alias"] for r in rows] if isinstance(rows, list) else list(rows.keys())
sys.exit(0 if alias in aliases else 1)
PY
    then
        precheck_registry=true
    fi
fi

if [[ -f "${TOKEN_FILE}" ]]; then
    precheck_token=true
fi

if [[ -f "${TAKEOUT_ZIP}" ]] || [[ -f "${TAKEOUT_TGZ}" ]]; then
    precheck_takeout=true
fi

if [[ "${precheck_registry}" != "true" ]]; then
    echo "ERROR: precondition FAIL — departments.json missing or alias '${DEPARTMENT}' not registered (${DEPARTMENTS_FILE})" >&2
    exit 2
fi
if [[ "${precheck_token}" != "true" ]]; then
    echo "ERROR: precondition FAIL — token file missing at ${TOKEN_FILE}" >&2
    exit 2
fi
if [[ "${precheck_takeout}" != "true" ]]; then
    echo "ERROR: precondition FAIL — takeout archive missing (${TAKEOUT_ZIP} or ${TAKEOUT_TGZ})" >&2
    exit 2
fi

# ----- STEP execution -----
STARTED_ISO="$(python3 -c 'from datetime import datetime, timezone; print(datetime.now(timezone.utc).isoformat())')"
STAMP="$(date -u +%Y%m%d-%H%M%S)"
LOG_FILE="${REPORT_DIR}/integration-gate-${STAMP}.log.jsonl"
REPORT_FILE="${REPORT_DIR}/integration-gate-${STAMP}.md"

# Reset log atomically.
: > "${LOG_FILE}"

# Emit meta line up-front so report_from_log can be invoked on a
# partial log if a STEP aborts the script.
python3 - "${LOG_FILE}" "${DEPARTMENT}" "${STARTED_ISO}" "${precheck_registry}" "${precheck_token}" "${precheck_takeout}" <<'PY'
import json, sys
log_path, alias, started, p_reg, p_tok, p_tak = sys.argv[1:7]

# Best-effort branch lookup. Falls back to "unknown" in detached HEAD.
import subprocess
try:
    branch = subprocess.check_output(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"], text=True
    ).strip() or "unknown"
except Exception:
    branch = "unknown"

with open(log_path, "a", encoding="utf-8") as f:
    f.write(json.dumps({
        "type": "meta",
        "spec_id": "spec-020",
        "operator_alias": alias,
        "branch_name": branch,
        "started_iso": started,
        "finished_iso": started,
        "precheck_registry": p_reg == "true",
        "precheck_token": p_tok == "true",
        "precheck_takeout": p_tak == "true",
    }) + "\n")
PY

FAIL_EXIT=0

run_step() {
    local step_num="$1"
    shift
    local note="$1"
    shift
    local start_ts end_ts elapsed exit_code
    start_ts=$(python3 -c 'import time; print(time.monotonic())')
    set +e
    "$@"
    exit_code=$?
    set -e
    end_ts=$(python3 -c 'import time; print(time.monotonic())')
    elapsed=$(python3 -c "print(${end_ts} - ${start_ts})")
    python3 - "${LOG_FILE}" "${step_num}" "${exit_code}" "${elapsed}" "${note}" <<'PY'
import json, sys
log_path, step, exit_code, elapsed, note = sys.argv[1:6]
with open(log_path, "a", encoding="utf-8") as f:
    f.write(json.dumps({
        "type": "step",
        "step": int(step),
        "exit": int(exit_code),
        "elapsed_seconds": float(elapsed),
        "bypass": None,
        "note": note or None,
    }) + "\n")
PY
    if [[ "${exit_code}" -ne 0 ]]; then
        FAIL_EXIT=3
    fi
}

# STEP 1 — environment diagnostics (quickstart.md §0 STEP 1)
run_step 1 "tube-scout doctor" tube-scout doctor

# STEP 2 — Takeout ingest (quickstart.md §0 STEP 2)
#
# Production CLI requires --department <alias> (department alias) and
# --takeout-dir <path> (decompressed Google Takeout root). spec 021
# T025 — moved from the legacy --channel alias to the canonical
# --department flag (FR-008 gate now byte-identical with the new
# production surface; --channel is preserved as a deprecation alias
# until 0.7.0).
run_step 2 "tube-scout collect ingest --department ${DEPARTMENT} --takeout-dir ${TAKEOUT_DIR}" \
    tube-scout collect ingest --department "${DEPARTMENT}" --takeout-dir "${TAKEOUT_DIR}"

# STEP 3 — caption embeddings (quickstart.md §0 STEP 3)
run_step 3 "tube-scout content embed --department ${DEPARTMENT}" \
    tube-scout content embed --department "${DEPARTMENT}"

# STEP 4 — reuse analyze (quickstart.md §0 STEP 4)
run_step 4 "tube-scout reuse analyze --department ${DEPARTMENT}" \
    tube-scout reuse analyze --department "${DEPARTMENT}"

# STEP 5 — reuse status (quickstart.md §0 STEP 5)
run_step 5 "tube-scout reuse status --department ${DEPARTMENT}" \
    tube-scout reuse status --department "${DEPARTMENT}"

# STEP 6 — report.html presence (quickstart.md §0 STEP 6)
step6_start=$(python3 -c 'import time; print(time.monotonic())')
set +e
report_glob=(projects/*/reuse-department/"${DEPARTMENT}"/report.html)
if [[ -f "${report_glob[0]}" ]]; then
    step6_exit=0
else
    step6_exit=1
fi
set -e
step6_end=$(python3 -c 'import time; print(time.monotonic())')
step6_elapsed=$(python3 -c "print(${step6_end} - ${step6_start})")
python3 - "${LOG_FILE}" "${step6_exit}" "${step6_elapsed}" "${DEPARTMENT}" <<'PY'
import json, sys
log_path, exit_code, elapsed, alias = sys.argv[1:5]
with open(log_path, "a", encoding="utf-8") as f:
    f.write(json.dumps({
        "type": "step",
        "step": 6,
        "exit": int(exit_code),
        "elapsed_seconds": float(elapsed),
        "bypass": None,
        "note": f"test -f projects/*/reuse-department/{alias}/report.html",
    }) + "\n")
PY
if [[ "${step6_exit}" -ne 0 ]]; then
    FAIL_EXIT=3
fi

# Patch the meta finished_iso line in-place by appending a final
# rendering call to integration_gate_report.write.
FINISHED_ISO="$(python3 -c 'from datetime import datetime, timezone; print(datetime.now(timezone.utc).isoformat())')"

python3 - "${LOG_FILE}" "${REPORT_FILE}" "${FINISHED_ISO}" "${OPERATOR_REVIEW}" <<'PY'
import json, sys
from datetime import datetime
from pathlib import Path

log_path = Path(sys.argv[1])
report_path = Path(sys.argv[2])
finished_iso = sys.argv[3]
operator_review = sys.argv[4]

# Rewrite meta line with the final finished_iso, preserving everything else.
lines = log_path.read_text(encoding="utf-8").splitlines()
out_lines = []
for raw in lines:
    if not raw.strip():
        continue
    obj = json.loads(raw)
    if obj.get("type") == "meta":
        obj["finished_iso"] = finished_iso
    out_lines.append(json.dumps(obj))
log_path.write_text("\n".join(out_lines) + "\n", encoding="utf-8")

from tube_scout.services.integration_gate_report import (
    render,
    report_from_log,
    _atomic_write_text,
)

report = report_from_log(log_path, operator_review_text=operator_review)
body = render(report)
_atomic_write_text(report_path, body)
PY

echo "Integration gate report written: ${REPORT_FILE}"
echo "Integration gate log written:    ${LOG_FILE}"

exit "${FAIL_EXIT}"
