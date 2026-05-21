# spec 020 — Fixture Layout

Cross-Spec Integration Closure (F-1 ~ F-5) test fixtures.

**Authoritative filename + invariant definitions**: see
`specs/020-cross-spec-integration-closure/contracts/cross_spec_migration.contract.md`
(this README is a navigation aid; the contract wins on any drift).

## Purpose

Fixtures in this directory capture **prior-state SQLite schemas** from
spec 011 / 017 / 018 so that the spec 020 migration path (v4 → v5) can
be exercised under fresh-baseline conditions, not just on developer
machines that have already evolved through every prior migration.

Without these fixtures the upgrade tests collapse into tautologies
(asserting a v5 DB stays v5). The zero-base operator simulation that
produced spec 020's F-1 ~ F-5 defect set proved this gap is real.

## File names (built in Phase 2 T010 — not yet present)

The `_schema_version` row count is the **objective verifiable invariant**
each fixture must satisfy; the contract makes this the test surface for
FR-018, not narrative descriptions of which tables happen to be present.

| File | `_schema_version` rows | Invariant |
|---|---|---|
| `v4_after_spec011.db` | 1 | `('spec-011', 'v1', …)` only |
| `v4_after_spec017.db` | 3 | `spec-011`, `spec-013`, `spec-017` (one row each) |
| `v4_after_spec018.db` | 4 | `spec-011`, `spec-013`, `spec-017`, `spec-018` — actual production shape |

Each `.db` file is < 50 KB (schema + a handful of representative rows).

## Build script

Fixtures are produced deterministically by:

```
tests/fixtures/spec020/build_v4_fixtures.py
```

The build script lands in Phase 2 (T010). It is committed alongside the
.db files so the fixture content stays inspectable and regeneratable.

Do **not** edit the `.db` files by hand — re-run the build script and
commit the resulting bytes.

## Boundary

These fixtures are read-only inputs to the v4 → v5 migration tests in
`tests/integration/spec020/` (see plan.md §Test Strategy). They MUST
NOT be mutated in place by any test; tests must `shutil.copy` to a
tmp_path first.
