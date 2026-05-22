#!/usr/bin/env bash
# tests/shell/test_envrc_activation.sh
#
# Spec 021 Companion Work — verify `.envrc` flake-activation logic for
# the five documented `.envrc.local` layouts plus the
# `TUBE_SCOUT_NO_FLAKE=1` opt-out escape hatch.
#
# Mocks direnv stdlib (`use`, `source_env`, `source_env_if_exists`,
# `dotenv_if_exists`) and asserts which branch of `.envrc` fires per
# case. No actual `direnv` or `nix` invocation — pure shell-level
# branch coverage so the script runs anywhere with bash.
#
# Run from repo root:
#
#   bash tests/shell/test_envrc_activation.sh
#
# Exits 0 when all six cases pass; non-zero otherwise.

set -uo pipefail

REPO_ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
ENVRC="${REPO_ROOT}/.envrc"

if [ ! -f "$ENVRC" ]; then
  echo "ERROR: .envrc not found at $ENVRC" >&2
  exit 2
fi

TEST_DIR=$(mktemp -d -t envrc-test-XXXXXX)
trap 'rm -rf "$TEST_DIR"' EXIT

PASS=0
FAIL=0

# Mock direnv stdlib. Each mock appends a marker to CALLS so we can
# assert *which* function fired with what args. Defined as plain
# functions so they're scoped to the current shell when `.envrc` is
# sourced.
CALLS=""
use() { CALLS="${CALLS}use:$*;"; }
source_env() { CALLS="${CALLS}source_env:$1;"; }
source_env_if_exists() {
  if [ -f "$1" ]; then
    CALLS="${CALLS}source_env_if_exists:$1;"
  fi
}
dotenv_if_exists() { :; }  # secrets loader is irrelevant to branch logic

run_case() {
  local name="$1" envrc_local_content="$2" no_flake="$3" expected="$4"

  cd "$TEST_DIR"
  rm -f .envrc.local
  if [ -n "$envrc_local_content" ]; then
    printf '%s\n' "$envrc_local_content" > .envrc.local
  fi

  if [ "$no_flake" = "1" ]; then
    export TUBE_SCOUT_NO_FLAKE=1
  else
    unset TUBE_SCOUT_NO_FLAKE
  fi

  CALLS=""
  # shellcheck source=/dev/null
  source "$ENVRC"

  if [ "$CALLS" = "$expected" ]; then
    printf 'PASS: %s\n' "$name"
    PASS=$((PASS + 1))
  else
    printf 'FAIL: %s\n' "$name"
    printf '       expected: %s\n' "$expected"
    printf '       got:      %s\n' "$CALLS"
    FAIL=$((FAIL + 1))
  fi
}

# Spec 021 idea.md / spec.md — 5 documented .envrc.local cases.
run_case "1. absent" "" 0 \
  "use:flake;"

run_case "2. commented (only '# use flake' line)" "# use flake .#gpu" 0 \
  "use:flake;source_env_if_exists:.envrc.local;"

run_case "3. env-only ('export FOO=bar')" "export FOO=bar" 0 \
  "use:flake;source_env_if_exists:.envrc.local;"

run_case "4. default-flake ('use flake')" "use flake" 0 \
  "source_env:.envrc.local;"

run_case "5. GPU-flake ('use flake .#gpu')" "use flake .#gpu" 0 \
  "source_env:.envrc.local;"

# Bonus — Gemini Risk 1 opt-out escape hatch.
run_case "6. opt-out (TUBE_SCOUT_NO_FLAKE=1 with active GPU local)" "use flake .#gpu" 1 \
  ""

printf '\n===== %d passed, %d failed =====\n' "$PASS" "$FAIL"

[ "$FAIL" -eq 0 ]
