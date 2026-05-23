# Spec 022 Phase 5 — 48 RED carry-over classification (T022)

| Field | Value |
|---|---|
| Branch | `022-runtime-stability-vocab-cleanup` |
| HEAD | `57f494b5b717c51dccc582568ee867bd0841b014` |
| Baseline | 3243 PASS · **48 FAIL** · 17 SKIP · 9 xfailed |
| Spec | `specs/022-runtime-stability-vocab-cleanup/spec.md` FR-005 |
| Source | `/tmp/spec022-pytest-baseline.txt` |
| Author | Developer agent (TDD), 2026-05-23 |

This report classifies the 48 RED failures inherited from spec 020 Phase 8 G1 into the (A) / (B) / (C) categories required by tasks T023 / T024 / T025. **No source or test file is modified by T022** — this is classification-only.

The classification is anchored on the principle in `feedback_test_pass_source_only.md`: **source code is the default fix path**; tests are only edited when a spec/policy change made them stale.

---

## Drift families

The 48 failures cluster into **8 drift families**. Each family shares one root cause, so T023 / T024 / T025 commits can be grouped by family.

### F1 — `tube-scout` subprocess PATH drift (test-side; B)

**Tests (17)**: 4× `tests/contract/test_admin_add_department_contract.py`, 1× `tests/contract/test_admin_list_contract.py::TestAdminListSpec020`, 6× `tests/contract/test_collect_takeout_contract.py`, 6× `tests/unit/test_admin_add_department.py`.

**Root cause**: helper `_run(...)` uses `shutil.which("tube-scout") or "tube-scout"` and then `subprocess.run([bin, ...])`. Under pytest the `.venv/bin` is not on `$PATH`, so `shutil.which` returns `None`, falls back to the literal string `"tube-scout"`, and the kernel raises `FileNotFoundError: [Errno 2] No such file or directory: 'tube-scout'`. The binary itself exists at `.venv/bin/tube-scout` — production is fine; the test helper is fragile.

**Recommended category**: **B** (test-side stale). The fix is one helper edit (resolve absolute path via `Path(sys.executable).parent / "tube-scout"` fallback) repeated across 4 files. Spec 020 contract is not violated — production CLI works when invoked through a venv-activated shell.

### F2 — spec 020 F-1 registry-unification: alias / channel_id pattern drift (test-side; B)

**Tests (10)**: 3× `tests/adversary/test_global_audit_combinations.py::TestCombo01NewStaffWrongToken`, 1× `tests/adversary/test_global_audit_env_conditions.py::TestB07Concurrency::test_save_registry_overwrites_atomically`, 1× `tests/adversary/test_global_audit_user_personas.py::TestA05WrongPermissionsTA::test_unregistered_channel_alias_raises_key_error`, 1× `tests/adversary/test_global_audit_user_personas.py::TestA05WrongPermissionsTA::test_token_file_missing_for_registered_channel`, 1× `tests/adversary/test_global_audit_user_personas.py::TestA05WrongPermissionsTA::test_mixed_case_alias_lookup`, 1× `tests/adversary/test_multichannel_adversary.py::TestWrongChannelAliasAttacker::test_duplicate_alias_overwrites_in_registry`, 2× `tests/adversary/test_multichannel_adversary.py::TestCorruptRegistryAttacker` (`test_missing_required_fields_raises`, `test_wrong_type_channel_id`), 1× `tests/integration/test_global_audit_module_combo.py::TestMC7AuthTokenRefresh::test_registry_load_save_roundtrip`.

**Root cause**: tests construct `ChannelRegistration` with stub aliases such as `dept_a` (underscore), `UCnurse` (short id), `UCa` (3 chars), `간호학과` (non-ASCII), then call `save_registry(...)` which now (spec 020 F-1) re-validates against `DepartmentEntry` patterns `^[a-z][a-z0-9\-]{0,30}[a-z0-9]$` and `^UC[A-Za-z0-9_\-]{22}$`. Pydantic raises before the test can exercise its actual assertion. The legacy `ChannelRegistration` model from spec 003 had no such constraint; tests still use spec 003 stub strings.

**Recommended category**: **B**. Update stubs to spec 020-compliant values (`dept-a`, `UCabcdefghijklmnopqrstuv`) — the *intent* of each test (duplicate handling, missing-token detection, type-mismatch rejection) is preserved by tightening the inputs. Spec 020 F-1 is the *authority*; tests must conform.

### F3 — spec 020 F-1 registry-unification: `load_registry(tokens_dir)` no longer reads tokens-local channels.json (test-side; B)

**Tests (3)**: `tests/adversary/test_global_audit_combinations.py::TestCombo01NewStaffWrongToken::test_empty_channels_json_all_aliases_fail`, `tests/adversary/test_global_audit_combinations.py::TestCombo08NewMachineDiskError::test_tokens_dir_auto_creation_on_load`, `tests/adversary/test_global_audit_user_personas.py::TestA05WrongPermissionsTA::test_channel_id_alias_confusion`, `tests/adversary/test_global_audit_user_personas.py::TestA10NewMachineUser` (2: `test_load_registry_creates_tokens_dir`, `test_empty_channels_json_returns_empty_dict`).

Total: **5 tests** (Combo01 *empty_channels_json_all_aliases_fail* + Combo08 *tokens_dir_auto_creation* + A05 *channel_id_alias_confusion* + A10 *load_registry_creates_tokens_dir* + A10 *empty_channels_json_returns_empty_dict*).

**Root cause**: spec 020 F-1 made `~/.config/tube-scout/departments.json` (resolved via `registry_writer.get_registry_path()` → `get_config_dir()` → `TUBE_SCOUT_CONFIG_DIR`) the *single authority*. The `tokens_path` argument to `load_registry` is now used only to `mkdir(parents=True, exist_ok=True)` and to synthesise per-row `token_path`. Tests that pass a fresh `tmp_path / "empty_tokens"` and expect `len(result) == 0` are seeing rows from the unified registry (the `tests/conftest.py` autouse `_isolated_tokens_dir` seeds a `nursing` channels.json, which `load_registry` then auto-migrates into the unified file).

**Recommended category**: **B**. Either (a) set `monkeypatch.setenv("TUBE_SCOUT_CONFIG_DIR", str(tmp_path))` per test to isolate the unified registry too, or (b) re-assert the spec 020 contract (load_registry reads from CONFIG_DIR / departments.json, not tokens_dir / channels.json). Both are test-side. Spec 020 F-1 cutover is the authority.

### F4 — spec 020 F-1 + spec 020 admin CLI: `--display` + 3-env-var legacy options drift (test-side; B)

**Tests (8)**: 6× `tests/integration/test_admin_add_department.py`, 1× `tests/integration/test_admin_dropdown_refresh.py::test_add_department_via_cli_refreshes_jobs_new_dropdown`, 1× `tests/integration/test_admin_flow.py::TestAdminFlowEndToEnd::test_auth_registry_roundtrip`.

**Root cause**: tests invoke `admin add-department --alias … --display X --channel-id-env … --client-secret-env … --api-key-env … --no-oauth-consent`. Spec 020 F-1 kept `--display` (legacy alias for one release per spec 020 closure board) but made `--channel-id` (UC...22자) or `--from-takeout` *mandatory*. Tests pre-date that cutover and never pass either, so the CLI exits 2 with `"--channel-id (UC...22자) 또는 --from-takeout <path> 중 하나는 필수입니다."`.

**Recommended category**: **B**. Add `--channel-id UCabcdefghijklmnopqrstuv` (or equivalent valid UC...22-char stub) to each test invocation. Spec 020 F-1 contract is the authority — the spec 016 RED intent (auto-create dirs, duplicate detection, alias validation) is preserved by updating the invocation.

### F5 — spec 020 F-1 registry-unification: dict-key `extra_fields` migration prompt path (test-side; B)

**Tests (1)**: `tests/adversary/test_multichannel_adversary.py::TestConcurrencyChaosAgent::test_old_format_registry_extra_fields`.

**Root cause**: test writes a *legacy* `channels.json` row with a Korean alias `"간호학과"` and extra `new_v5_field` / `analytics_enabled`, then calls `load_registry(tokens_dir)`. Spec 020 F-1 + spec 020 G-1 auto-migration sees a legacy row without `display_name` + `secret_env_var` and refuses non-TTY migration (`RegistryMigrationError: migration needs operator input for display_name and secret_env_var. Run interactively first...`). The intent ("future extra fields are silently ignored") is now subsumed by the migration prompt contract; the test's mental model is stale.

**Recommended category**: **B**. Either pre-seed `departments.json` instead of `channels.json`, or pre-seed `display_name` + `secret_env_var` in the legacy row to bypass the prompt.

### F6 — spec 019 `reuse_analyze` audit-writer stage drift (test-side; B)

**Tests (1)**: `tests/contract/test_audit_writer_v2_contract.py::test_stage_fieldnames_has_8_entries`.

**Root cause**: test asserts `len(STAGE_FIELDNAMES) == 10` (8 spec 013 stages + 2 spec 017 stages). Spec 019 added `reuse_analyze` to `STAGE_FIELDNAMES` (`src/tube_scout/services/audit_writer.py:155`), making the actual count **11**. The test name itself ("has_8_entries") signals it has not been updated since spec 019 landed.

**Recommended category**: **B**. Update assertion to include `"reuse_analyze"` in the expected set and rename the test (`test_stage_fieldnames_has_11_entries` or `…_has_known_stages`). Spec 019 is the authority.

### F7 — spec 020 F-3 ASR isolation: `transcribe_audio` patch path stale (test-side; B)

**Tests (1)**: `tests/integration/test_process_audio_pipeline.py::test_process_audio_transcript_json_written`.

**Root cause**: test patches `tube_scout.services.asr.transcribe_audio` but production code (`src/tube_scout/cli/collect.py:2287`) now calls `transcribe_via_isolated_venv` (spec 020 F-3 invariant §5: ASR runs in isolated `[asr]` venv, main process must not import faster-whisper). The patch is dead, real ASR is attempted, fails silently, no transcript JSON is written. The other tests in the same file (`_skip_asr` variants) pass because they take a different code path.

**Recommended category**: **B**. Patch `tube_scout.services.asr.transcribe_via_isolated_venv` instead. Spec 020 F-3 is the authority (also invariant §5 in CLAUDE.md).

### F8 — spec 020 F-3 + sys.modules contamination: ASR wrapper purity test (test-side; B, ambiguous)

**Tests (1)**: `tests/integration/test_asr_embed_isolation.py::test_asr_wrapper_module_importable`.

**Root cause**: test asserts `"faster_whisper" not in sys.modules` after importing the wrapper. Passes in isolation (`pytest tests/integration/test_asr_embed_isolation.py` → 14 PASS). Fails in the full suite — some earlier test imports `faster_whisper` and leaves it in `sys.modules`. The production wrapper module is correctly lazy (the test passes in isolation), so this is not a production bug.

**Recommended category**: **B (with note)**. Cleanest fix is to add a per-test `sys.modules.pop("faster_whisper", None)` in setup/fixture. *Ambiguity*: if the contract is "no other code may ever pre-import faster_whisper," that's a stricter source-side claim and would be A. The wrapper-purity intent is preserved by the in-isolation pass; the full-suite cross-test pollution is a test-housekeeping concern. **Recommend B; surface to lead for confirmation.**

### F9 — `TranscriptService` API surface drift: transcripts resume path (test-side; B)

**Tests (4)**: `tests/integration/test_transcripts_resume.py::TestPartialThenResume::test_three_of_five_cached_two_fetched`, `::TestForceRefreshOverridesCache::test_force_refresh_refetches_all`, `::TestCorruptCacheRefetches::test_corrupt_cache_refetched`, `::TestEmptySegmentsRefetches::test_empty_segments_refetched`.

**Root cause**: tests mock `tube_scout.services.transcript.TranscriptService` and seed a project with `_make_project_with_videos(...)`. Production `collect transcripts` (`src/tube_scout/cli/collect.py:1142`) still uses `TranscriptService`, but its video-id resolution now reads `mgr.collect_dir / "channels" / <channel_id> / videos_meta.json` (spec 017 / 018 path layout). Tests seed videos in a different layout, so `video_ids_to_collect == []` → exit 1 → `fetch_transcript.call_count == 0`. Spec 017/018 layout cutover made the test's seed-fixture stale.

**Recommended category**: **B**. Adjust the seed fixture to write `videos_meta.json` at the spec 017/018 path. Production behavior is correct.

---

## Classification matrix

| # | test_id | cluster | category | fix-path 1-line |
|---|---|---|---|---|
| 1 | `tests/adversary/test_global_audit_combinations.py::TestCombo01NewStaffWrongToken::test_register_then_use_wrong_alias` | F2 | B | Replace stub alias `dept_a` → `dept-a` + UC...22-char id |
| 2 | `tests/adversary/test_global_audit_combinations.py::TestCombo01NewStaffWrongToken::test_channel_id_mismatch_detection` | F2 | B | Replace stub channel_id with valid UC...22-char value |
| 3 | `tests/adversary/test_global_audit_combinations.py::TestCombo01NewStaffWrongToken::test_empty_channels_json_all_aliases_fail` | F3 | B | Set `TUBE_SCOUT_CONFIG_DIR=tmp_path` to isolate unified registry |
| 4 | `tests/adversary/test_global_audit_combinations.py::TestCombo08NewMachineDiskError::test_tokens_dir_auto_creation_on_load` | F3 | B | Same: isolate `TUBE_SCOUT_CONFIG_DIR` per test |
| 5 | `tests/adversary/test_global_audit_env_conditions.py::TestB07Concurrency::test_save_registry_overwrites_atomically` | F2 | B | Replace `dept_a` / `UCa` with spec 020 pattern-compliant stubs |
| 6 | `tests/adversary/test_global_audit_user_personas.py::TestA05WrongPermissionsTA::test_unregistered_channel_alias_raises_key_error` | F2 | B | Conform stub to spec 020 alias/channel_id pattern |
| 7 | `tests/adversary/test_global_audit_user_personas.py::TestA05WrongPermissionsTA::test_token_file_missing_for_registered_channel` | F2 | B | Conform stub to spec 020 alias/channel_id pattern |
| 8 | `tests/adversary/test_global_audit_user_personas.py::TestA05WrongPermissionsTA::test_channel_id_alias_confusion` | F3 | B | Set `TUBE_SCOUT_CONFIG_DIR=tmp_path` to isolate |
| 9 | `tests/adversary/test_global_audit_user_personas.py::TestA05WrongPermissionsTA::test_mixed_case_alias_lookup` | F2 | B | Replace alias `간호 학과` Korean strings with ASCII pattern |
| 10 | `tests/adversary/test_global_audit_user_personas.py::TestA10NewMachineUser::test_load_registry_creates_tokens_dir` | F3 | B | Set `TUBE_SCOUT_CONFIG_DIR=tmp_path` to isolate |
| 11 | `tests/adversary/test_global_audit_user_personas.py::TestA10NewMachineUser::test_empty_channels_json_returns_empty_dict` | F3 | B | Set `TUBE_SCOUT_CONFIG_DIR=tmp_path` to isolate |
| 12 | `tests/adversary/test_multichannel_adversary.py::TestWrongChannelAliasAttacker::test_duplicate_alias_overwrites_in_registry` | F2 | B | Conform stub to spec 020 pattern |
| 13 | `tests/adversary/test_multichannel_adversary.py::TestCorruptRegistryAttacker::test_missing_required_fields_raises` | F2 | B | Conform stub to spec 020 pattern |
| 14 | `tests/adversary/test_multichannel_adversary.py::TestCorruptRegistryAttacker::test_wrong_type_channel_id` | F2 | B | Conform stub to spec 020 pattern |
| 15 | `tests/adversary/test_multichannel_adversary.py::TestConcurrencyChaosAgent::test_old_format_registry_extra_fields` | F5 | B | Pre-seed `departments.json` (or full legacy row w/ display_name + secret_env_var) |
| 16 | `tests/contract/test_admin_add_department_contract.py::TestAdminAddDepartmentContract::test_combination_a_spec020_canonical_exit0` | F1 | B | Resolve `tube-scout` absolute path via `sys.executable` parent |
| 17 | `tests/contract/test_admin_add_department_contract.py::TestAdminAddDepartmentContract::test_combination_b_legacy_display_still_works_exit0` | F1 | B | Same |
| 18 | `tests/contract/test_admin_add_department_contract.py::TestAdminAddDepartmentContract::test_combination_c_partial_legacy_env_exit2` | F1 | B | Same |
| 19 | `tests/contract/test_admin_add_department_contract.py::TestAdminAddDepartmentContract::test_combination_d_missing_channel_id_exit2` | F1 | B | Same |
| 20 | `tests/contract/test_admin_list_contract.py::TestAdminListSpec020::test_list_returns_rows_from_unified_registry` | F1 | B | Same |
| 21 | `tests/contract/test_audit_writer_v2_contract.py::test_stage_fieldnames_has_8_entries` | F6 | B | Update assertion to include `reuse_analyze` (11 entries) |
| 22 | `tests/contract/test_collect_takeout_contract.py::TestCollectTakeoutErrorCases::test_unregistered_alias_exit1` | F1 | B | Resolve `tube-scout` absolute path |
| 23 | `tests/contract/test_collect_takeout_contract.py::TestCollectTakeoutErrorCases::test_missing_takeout_dir_exit1` | F1 | B | Same |
| 24 | `tests/contract/test_collect_takeout_contract.py::TestCollectTakeoutErrorCases::test_missing_channel_csv_exit1` | F1 | B | Same |
| 25 | `tests/contract/test_collect_takeout_contract.py::TestCollectTakeoutErrorCases::test_missing_video_csv_exit1` | F1 | B | Same |
| 26 | `tests/contract/test_collect_takeout_contract.py::TestCollectTakeoutErrorCases::test_missing_channel_title_column_exit1` | F1 | B | Same |
| 27 | `tests/contract/test_collect_takeout_contract.py::TestCollectTakeoutErrorCases::test_missing_video_id_column_exit1` | F1 | B | Same |
| 28 | `tests/integration/test_admin_add_department.py::test_add_department_writes_departments_json` | F4 | B | Add `--channel-id UC...22` arg |
| 29 | `tests/integration/test_admin_add_department.py::test_add_department_rejects_duplicate_alias` | F4 | B | Same |
| 30 | `tests/integration/test_admin_add_department.py::test_add_department_validates_alias_pattern` | F4 | B | Same |
| 31 | `tests/integration/test_admin_add_department.py::test_add_department_fails_when_env_missing` | F4 | B | Same |
| 32 | `tests/integration/test_admin_add_department.py::test_add_department_records_operator_action` | F4 | B | Same |
| 33 | `tests/integration/test_admin_add_department.py::test_add_department_no_oauth_consent_flag_skips_browser` | F4 | B | Same |
| 34 | `tests/integration/test_admin_dropdown_refresh.py::test_add_department_via_cli_refreshes_jobs_new_dropdown` | F4 | B | Same |
| 35 | `tests/integration/test_admin_flow.py::TestAdminFlowEndToEnd::test_auth_registry_roundtrip` | F4 | B | Same |
| 36 | `tests/integration/test_asr_embed_isolation.py::test_asr_wrapper_module_importable` | F8 | B | Add per-test `sys.modules.pop("faster_whisper", None)` setup (ambiguous — see F8 note) |
| 37 | `tests/integration/test_global_audit_module_combo.py::TestMC7AuthTokenRefresh::test_registry_load_save_roundtrip` | F2 | B | Replace Korean alias `간호학과` with spec 020 ASCII pattern stub |
| 38 | `tests/integration/test_process_audio_pipeline.py::test_process_audio_transcript_json_written` | F7 | B | Patch `transcribe_via_isolated_venv` (not `transcribe_audio`) |
| 39 | `tests/integration/test_transcripts_resume.py::TestPartialThenResume::test_three_of_five_cached_two_fetched` | F9 | B | Update seed fixture to spec 017/018 `videos_meta.json` layout |
| 40 | `tests/integration/test_transcripts_resume.py::TestForceRefreshOverridesCache::test_force_refresh_refetches_all` | F9 | B | Same |
| 41 | `tests/integration/test_transcripts_resume.py::TestCorruptCacheRefetches::test_corrupt_cache_refetched` | F9 | B | Same |
| 42 | `tests/integration/test_transcripts_resume.py::TestEmptySegmentsRefetches::test_empty_segments_refetched` | F9 | B | Same |
| 43 | `tests/unit/test_admin_add_department.py::TestAdminEnsuresRuntimeDirs::test_add_department_creates_state_dir_when_missing` | F1 | B | Resolve `tube-scout` absolute path |
| 44 | `tests/unit/test_admin_add_department.py::TestAddDepartmentSpec020Success::test_canonical_invocation_succeeds` | F1 | B | Same |
| 45 | `tests/unit/test_admin_add_department.py::TestAddDepartmentMissingRequiredOption::test_missing_channel_id_exits_two` | F1 | B | Same |
| 46 | `tests/unit/test_admin_add_department.py::TestAddDepartmentMissingRequiredOption::test_partial_legacy_env_options_rejected` | F1 | B | Same |
| 47 | `tests/unit/test_admin_add_department.py::TestAddDepartmentLegacyCompat::test_legacy_display_still_accepted` | F1 | B | Same |
| 48 | `tests/unit/test_admin_add_department.py::TestAddDepartmentDuplicateAlias::test_duplicate_alias_exits_two` | F1 | B | Same |
| 49 | `tests/integration/test_zero_base_simulation.py::TestStepInvocation::test_step_commands_match_quickstart_byte_for_byte` | F10 | B | Align expected argv with `scripts/integration-gate.sh:225` (add `--takeout-dir takeouts/<dept>/` to STEP 2) — `--ignore` 옵션으로 base baseline 에서 누락됨 |

---

### F10 — scripts/integration-gate.sh argv drift (test-side; B, post-hoc addition)

**Tests (1)**: `tests/integration/test_zero_base_simulation.py::TestStepInvocation::test_step_commands_match_quickstart_byte_for_byte`.

**Root cause**: classification 시 closure 세션이 `--ignore=tests/integration/test_zero_base_simulation.py` 옵션을 사용해 baseline 에 누락. 본 test 는 `integration-gate.sh` 의 shim log argv 를 검증하는 자동 정합 게이트 (spec 021 FR-008 의 zero-base 시뮬 surface). expected argv 의 STEP 2 가 `["collect", "ingest", "--department", "nursing"]` 였으나, `scripts/integration-gate.sh:225` 의 권위는 `--takeout-dir ${TAKEOUT_DIR}` 까지 항상 전달 (line 87 의 default `takeouts/${DEPARTMENT}/`). spec 021 era 의 결정이라 spec 022 wave 회귀 아님 — *base `fbbdbcb` 시점에 이미 RED* (단 다른 원인 `ModuleNotFoundError: No module named 'tube_scout'` 로 mask 되어 있었음).

**Recommended category**: **B**. test expected 의 STEP 2 row 를 script 권위 반영하도록 갱신 — 1 file 1 commit. fix commit: `2da5409 test(integration): align test_step_commands expected with integration-gate.sh:225 (spec 022 F10)`.

---

## Final tally

| Category | Count | Drift families |
|---|---|---|
| **A** — production-blocker (source fix) | **0** | — |
| **B** — test-side stale (test fix) | **49** | F1 (17) + F2 (10) + F3 (5) + F4 (8) + F5 (1) + F6 (1) + F7 (1) + F8 (1) + F9 (4) + F10 (1) |
| **C** — deprecated (xfail/skip marker) | **0** | — |
| **Total** | **49** | 10 |

Spec 022 estimate was (A) 5 / (B) 25 / (C) 11; **actual is (A) 0 / (B) 49 / (C) 0**. All 48 failures are spec 020/017/018/019 cutover drift inside test fixtures and helper code — no test in the carry-over set asserts a contract production currently violates, and no test asserts behavior the project has *removed*. Every failing test still has a meaningful intent that can be preserved by updating its inputs / patch path / seed layout to the post-cutover authority.

---

## Processing plan

### T023 — (A) production-blocker source fix

**Empty bucket — no source fix required.**

Spec 022 FR-005 anticipated up to 5 production-blocker failures. None survived. The session-`299b25b` G-1 fix (`_schema_version` stamp in `reuse_analyze`) had already closed the only Phase 3+4 regression; the remaining 48 carry-over are 100% test-side. T023 should be marked DONE (or N/A) with this report as evidence.

### T024 — (B) test-side stale fix

48 tests grouped into 8 commit families (one commit per drift family per CLAUDE.md §3.3 surgical scope):

1. **`test(contract,unit): resolve absolute tube-scout path in subprocess helper (F1)`** — 4 files, 17 tests: `tests/contract/test_admin_add_department_contract.py`, `tests/contract/test_admin_list_contract.py`, `tests/contract/test_collect_takeout_contract.py`, `tests/unit/test_admin_add_department.py`. Single helper edit per file (`_run` → resolve `Path(sys.executable).parent / "tube-scout"`).
2. **`test(adversary,integration): conform stub alias/channel_id to spec 020 patterns (F2)`** — 10 tests across `tests/adversary/test_global_audit_combinations.py`, `tests/adversary/test_global_audit_env_conditions.py`, `tests/adversary/test_global_audit_user_personas.py`, `tests/adversary/test_multichannel_adversary.py`, `tests/integration/test_global_audit_module_combo.py`. Replace `dept_a` → `dept-a`, `UCnurse` → `UCabcdefghijklmnopqrstuv`, `간호학과` → `nursing` etc.
3. **`test(adversary): isolate TUBE_SCOUT_CONFIG_DIR per test for load_registry (F3)`** — 5 tests in `test_global_audit_combinations.py` + `test_global_audit_user_personas.py`. Add `monkeypatch.setenv("TUBE_SCOUT_CONFIG_DIR", str(tmp_path))` to each fixture/test.
4. **`test(integration): add --channel-id to spec 020 admin add-department invocations (F4)`** — 8 tests in `test_admin_add_department.py` + `test_admin_dropdown_refresh.py` + `test_admin_flow.py`. Append `--channel-id UCabcdefghijklmnopqrstuv` to legacy-options invocations.
5. **`test(adversary): pre-seed departments.json for spec 020 migration test (F5)`** — 1 test in `test_multichannel_adversary.py::TestConcurrencyChaosAgent::test_old_format_registry_extra_fields`. Either pre-seed unified registry or supply display_name + secret_env_var to bypass migration prompt.
6. **`test(contract): include reuse_analyze in STAGE_FIELDNAMES expectation (F6)`** — 1 test in `test_audit_writer_v2_contract.py`. Update set + count + test name.
7. **`test(integration): patch transcribe_via_isolated_venv for process-audio pipeline (F7)`** — 1 test in `test_process_audio_pipeline.py`. Change patch target.
8. **`test(integration): clean sys.modules['faster_whisper'] before wrapper purity assert (F8)`** — 1 test in `test_asr_embed_isolation.py`. Add module-cleanup in fixture. *Note: ambiguous — surface to lead. If the spec 020 F-3 contract demands that NO test ever pre-imports faster_whisper, this becomes a downstream test-isolation enforcement task, not a single-test fix.*
9. **`test(integration): update transcripts_resume seed to spec 017/018 videos_meta path (F9)`** — 4 tests in `test_transcripts_resume.py`. Single helper fixture edit (`_make_project_with_videos`).

Total: **9 commits**, **48 tests → GREEN**.

### T025 — (C) deprecated xfail/skip marker

**Empty bucket — no test deserves xfail/skip.**

No test in the 48-RED set asserts a removed contract. Every failing test still encodes a useful intent for the post-cutover surface; the right fix is "update inputs/patch/seed to new authority" (T024), not "mark deprecated". T025 should be marked DONE / N/A.

If a future re-triage promotes a test to C (e.g. spec 023 decides to drop the legacy `channels.json` migration test entirely), this report's F5 row is the candidate.

---

## Acceptance criteria

After T023 + T024 + T025 complete:

- Baseline pytest run on branch `022-runtime-stability-vocab-cleanup` should report:
  - **3243 PASS + 48 newly-GREEN = 3291 PASS** (from T024 fixes)
  - **0 xfail/skip additions** (T025 is empty)
  - **0 unexpected RED** (no production change in this Phase)
  - SKIP / xfailed / deselected counts unchanged from baseline (17 / 9 / 38)
- No file under `src/tube_scout/` is modified by T022 / T024 / T025.
- T023 is closed N/A with a 1-line entry in spec 022 closure board citing this report.

---

## Ambiguities surfaced

1. **F8 (test_asr_wrapper_module_importable)** — could plausibly be A under a strict reading of spec 020 F-3 invariant §5 ("main `.venv` MUST NOT carry torch / faster-whisper"). The wrapper module itself is correctly lazy (passes in isolation). The contamination comes from some other test pre-importing `faster_whisper`. Treating it as B (per-test cleanup) is the surgical fix; treating it as A would require a global test-isolation enforcement (conftest-level `sys.modules` guard). Recommend B; surface to lead if the stricter reading is preferred.

2. **F3 (load_registry isolation)** — could be argued as A (a missing `TUBE_SCOUT_CONFIG_DIR` autouse fixture in `tests/conftest.py` is itself a test-infrastructure bug). The recommended B approach is per-test `monkeypatch.setenv`; the alternative is to extend the conftest `_isolated_tokens_dir` fixture to also isolate CONFIG_DIR. Either is purely test-side; classified B.

3. No other ambiguities. F1, F2, F4, F5, F6, F7, F9 are unambiguously B.
