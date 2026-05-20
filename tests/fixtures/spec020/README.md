# spec 020 — Fixture Layout

Cross-Spec Integration Closure (F-1 ~ F-5) test fixtures.

## Purpose

Fixtures in this directory capture **prior-state SQLite schemas** from
spec 011 / 017 / 018 so that the spec 020 migration path (v4 → v5) can
be exercised under fresh-baseline conditions, not just on developer
machines that have already evolved through every prior migration.

Without these fixtures the upgrade tests collapse into tautologies
(asserting a v5 DB stays v5). The zero-base operator simulation that
produced spec 020's F-1 ~ F-5 defect set proved this gap is real.

## File names (built in Phase 2 T010 — not yet present)

| File | Source spec | Schema version | Purpose |
|---|---|---|---|
| `baseline_v4_spec011.db` | spec 011 | v4 | Pre-reuse-detection state — only `content_reuse` skeleton |
| `baseline_v4_spec017.db` | spec 017 | v4 | Post-ingest unified state — `processing_status` + `quality_results` populated |
| `baseline_v4_spec018.db` | spec 018 | v4 | Post-idempotent-ingest state — `audio_fingerprint` rows + retry manifest evidence |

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
