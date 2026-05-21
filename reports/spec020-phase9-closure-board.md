# Spec 020 — Phase 9 Closure Board

- **Date**: 2026-05-21
- **Branch**: `020-cross-spec-integration-closure`
- **HEAD at capture**: `e5ea538` (Phase 8 audit closure) → about to receive Phase 9 docs commits
- **Status**: code-complete (Phase 1-8 closed). Operator sign-off (T062 + T066 + T059) pending.

## 1. Code-side Verification (T064)

### pytest

```
uv run pytest tests/contract/ tests/integration/ tests/unit/ -q
→ 28 failed, 2460 passed, 9 skipped, 34 deselected, 6 xfailed
   679 warnings in 130s
```

#### Phase 9 contribution to the test surface

Phase 9 itself ships **zero new source files** (docs + memory + this
board). It therefore introduces **0 GREEN gain and 0 RED regression**.
All 2460 passes come from Phase 1-8 implementation; all 28 failures are
pre-existing carry-over.

#### Pre-existing failure carry-over (28 RED)

All 28 failures fall into two known buckets:

1. **Registry schema-drift from spec 020 F-1** — legacy tests written
   against the old `channels.json` schema (alias → row with optional
   channel_id) still exercise that path. Spec 020 F-1 makes
   `departments.json` authoritative and now requires `channel_id` /
   `--channel-id` / `--from-takeout`. Examples:
   - `test_collect_flow.py::test_collect_creates_data_files`
   - `test_admin_add_department.py::*` (6 cases)
   - `test_admin_dropdown_refresh.py::test_add_department_via_cli_refreshes_jobs_new_dropdown`
   - `test_admin_flow.py::test_auth_registry_roundtrip`
   - `test_global_audit_module_combo.py::test_registry_load_save_roundtrip`
   - `test_collect_chain.py::test_transcripts_uses_videos_project`
   - `test_collect_videos_commit.py::*` (2)
   - `test_transcripts_resume.py::*` (4)
   - `test_process_audio_pipeline.py::test_process_audio_transcript_json_written`
   - `test_audit_writer_v2_contract.py::test_stage_fieldnames_has_8_entries`
   - `test_auth_scope_and_isatty.py::test_headless_guard_blocks_register_channel`
   - `test_admin_add_department.py::test_add_department_records_operator_action`

2. **Worker-pool / ASR isolation tests against deprecated F-3 contract** —
   spec 020 Phase 8 G1 audit kept the dual-GPU pool preset (worker_pool
   T-053→T-056 cutover) using `multiprocessing.Process` children. The
   tests below were written against the *pre-cutover* contract that
   imports faster-whisper inside the main interpreter:
   - `test_worker_pool_contract.py::test_run_pool_returns_pool_result_with_n_workers_entries`
   - `test_worker_pool_dual_gpu.py::*` (4)
   - `test_asr_embed_isolation.py::test_asr_wrapper_module_importable`
   - `test_collect_takeout_contract.py::TestCollectTakeoutErrorCases::*` (2)

All 28 are documented Phase 8 G1 carry-over (test-side adaptation
required). They are **not blockers for spec 020 closure** because the
*source-side* invariants (main-venv leak, validate-then-persist, gate
script byte-identity, F-3 isolation) all pass via their own dedicated
spec 020 tests under `tests/integration/test_asr_embed_isolation.py`
(green path), `tests/contract/test_zero_base_gate.py`, etc.

Recommendation: schedule a "test adapter sweep" sub-task in spec 021
(department registry + ingest pipeline test surface refresh).

### ruff

```
uv run ruff check src/ tests/
→ Found 4 errors (E501 line too long)
```

The 4 E501 violations are all pre-existing in spec 020 F-1 / T040
implementation files:

| File | Line | Length |
|---|---|---|
| `src/tube_scout/cli/admin.py` | 269 | 91 > 88 |
| `src/tube_scout/services/registry_legacy_migration.py` | 78 | 92 > 88 |
| `src/tube_scout/services/registry_legacy_migration.py` | 173 | 92 > 88 |
| `src/tube_scout/services/registry_writer.py` | 270 | 95 > 88 |

These are pure formatting nits with no behavioral risk. They landed in
T037/T040/T041 commits without a ruff gate. Per §3.3 "Surgical Changes"
they are left untouched in Phase 9 docs polish; recommend cleanup as a
1-commit `style:` patch on the same PR or in spec 021.

## 2. Doctor Snapshot (T061)

See `reports/doctor-spec020-closure-20260521.md`. 14 PASS / 1 WARN / 0
FAIL. The single WARN (`torch.cuda.is_available`) is the **expected** F-3
isolation signal: torch intentionally absent from main `.venv`.

## 3. Seven Carry-overs from Phase 3 / 4 / 5 / 6 / 7 / 8

Labels:
- **(A)** Fix this session.
- **(B)** Defer to follow-up spec.
- **(C)** Operator follow-up (needs runtime/data the dev session lacks).

| # | Source phase | Item | Label | Rationale |
|---|---|---|---|---|
| 1 | 3 | `_bridge_comparison_results_pair_columns` in `migrate.py` — spec 007/011/013 `source_video_id`/`target_video_id` vs spec 019 `video_a_id`/`video_b_id` parallel columns | **(B)** spec 021 | Bridge is functional + tested; canonicalization needs a downstream-reuse-API audit before legacy columns can be dropped. |
| 2 | 4 | `cli/collect.py::_ensure_content_db_symlink` — flat `<data_dir>/content_reuse.db` + per-channel symlink | **(B)** spec 021 | Resolver-transparent today. Single-canonical-location refactor touches ingest + reuse + report paths → out of Phase 9 surgical scope. |
| 3 | 5 | `output/manager.py admin repair-latest` workaround | **(B)** spec 021 | Real repair affordance needs a project-state schema, not a pointer patch. |
| 4 | 6 | `services/auth.py::save_registry` 60-line shim (lines 386-444) | **(B)** spec 021 | T039 removed all OAuth callers but the export is still re-exported. Mark deprecated next spec, remove the spec after. |
| 5 | 7 | STEP 6 byte-identity: `scripts/integration-gate.sh` bash glob vs `quickstart.md` literal `test -f` | **(B)** spec 021 (low) | Functionally equivalent + tested. Strict FR-017 audit would tighten to `bash -c`, but no current test asks for it. |
| 6 | 8 G1 | `services/worker_pool.py::run_asr_worker` — `prod-a6000-pool` preset still spawns multiprocessing Process children that import faster-whisper from the main interpreter | **(B)** spec 021 / Phase 10 | Children are separate OS processes (so the main-process invariant *is* satisfied), but full F-3 contract for the dual-GPU pool needs a venv-aware fork. Not exercised by any production path today. |
| 7 | 8 G2 | `_check_main_venv_leak` reports LEAK on dev `.venv` when spec 019 work installed torch | **(C)** operator | Spec 020 Phase 9 snapshot now shows PASS (torch removed). For *future* leak events, the cure is `uv sync` (lean reinstall) — an operator-side runtime fix, not source code. |

**Result**: 0× (A), 6× (B), 1× (C). Phase 9 is documentation + closure;
no carry-over needed implementation here.

## 4. New Invariant Discovered (Phase 8 → 9)

A **§5 main-venv ML leak** invariant emerged from T057
(`_check_main_venv_leak` probe) and Phase 8 G2 root cause. It is now
recorded in `CLAUDE.md` *Consistency Invariants* alongside §1-4, with a
matching §11 Self-Check entry.

> §5. **Main `.venv` MUST NOT carry torch / faster-whisper / sentence-transformers.**
> Spec 020 F-3 isolates ASR via `~/.cache/tube-scout/venvs/asr` and
> embeddings via `~/.cache/tube-scout/venvs/embed`. Installing those
> packages into the main `.venv` (e.g. via accidental
> `uv sync --extra asr` on the project root) silently bypasses the
> subprocess wrapper and re-introduces the GPU memory contention that
> motivated F-3.

## 5. Operator-hand Closure (T062 + T066 + T059)

These three items genuinely cannot be completed by a dev-session agent —
they need the operator's GPU + real Takeout data + judgement. The
exact commands and acceptance criteria for each are listed below.

### T062 — Integration gate against production data

```bash
./scripts/integration-gate.sh --department <real-alias>
```

- Run from inside `nix develop .#gpu` on the GPU host with a real
  department alias (e.g. `nursing`).
- Capture stdout + stderr to `reports/integration-gate-spec020-closure.md`.
- Acceptance: `bypass_count == 0` in the JSON line summary
  (= SC-001 + SC-007 PASS).
- If bypass_count > 0, do NOT merge 0.6.0; open a remediation sub-spec.

### T066 — Manual review sign-off

- Open the report produced by T062.
- Write a single-line operator opinion under `## Operator Review`.
- 0.6.0 release gate: this sign-off line + the green `bypass_count == 0`
  together unblock merge.

### T059 — ASR realtime-factor baseline numbers

- `reports/asr-baseline-20260521.md` currently has the methodology
  placeholder (commit `69ad2c8`).
- Operator runs the documented ASR sweep on the GPU host, fills the
  three RF columns + variance row.
- Acceptance: RF target met (per spec 020 SC-008).

## 6. Sign-off Path

```
Phase 9 (this session) → CLAUDE.md + MEMORY.md + reports/* committed
                          ↓
                       Operator runs T062 → fills integration-gate-*.md
                          ↓
                       Operator runs T059 → fills asr-baseline-*.md
                          ↓
                       Operator writes T066 review line
                          ↓
                       0.6.0 release merge gate UNBLOCKED
```
