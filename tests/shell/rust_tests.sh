#!/usr/bin/env bash
# tests/shell/rust_tests.sh
#
# Spec 023 T016 — Rust unit + integration test runner for the
# `tube-scout-reuse` crate (algorithm trust wave).
#
# Wraps `cargo test -p tube-scout-reuse` so CI / integration gates can
# call the Rust suite without knowing the cargo workspace root. Exits
# non-zero on any failed test or compile error.
#
# Forwards any extra args directly to cargo, e.g.:
#
#   tests/shell/rust_tests.sh -- --nocapture
#   tests/shell/rust_tests.sh --release
#   tests/shell/rust_tests.sh -- --ignored        # exercise Phase 3-B skips
#
# Run from repo root:
#
#   tests/shell/rust_tests.sh

set -euo pipefail

# Resolve repo-relative paths so the script works regardless of $PWD.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RUST_DIR="${SCRIPT_DIR}/../../rust"

if [ ! -d "${RUST_DIR}" ]; then
    echo "rust workspace not found at ${RUST_DIR}" >&2
    exit 2
fi

cd "${RUST_DIR}"
exec cargo test -p tube-scout-reuse "$@"
