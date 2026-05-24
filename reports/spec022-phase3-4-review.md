# Spec 022 Phase 3 + Phase 4 pair-programmer Review

- **Date**: 2026-05-23
- **Reviewer**: pair-programmer-1
- **Branch**: `022-runtime-stability-vocab-cleanup`
- **Branch HEAD**: `2918c77`
- **Base**: master `fbbdbcb`
- **Result**: **CONDITIONAL_PASS** (6/6 FR 코드+테스트 매핑 PASS, 단 1 critical 회귀 1건 발견 — `tests/contract/test_reuse_analyze_cli_contract.py` 19 RED)

---

## FR Traceability

| FR / SC | Implementation (commit + file:line) | Test (file) | acceptance scenarios 정합 | 판정 |
|---|---|---|---|---|
| **FR-001** (ZB-1 KINETO env inject) | `8083403` `src/tube_scout/cli/content.py:367-371` (env_overrides setdefault) + `src/tube_scout/services/isolated_venv.py:170` (env passthrough) | `tests/contract/test_embed_env_inject.py` (2 GREEN) | spec.md US1 acceptance 1 + `contracts/embed-wrapper-env-injection.md` Behavior Cases | **PASS** |
| **FR-002** (schema_version stamp + reuse_runs) | `834255a` `src/tube_scout/storage/content_db.py:1054-1062` (v4 stamp INSERT OR IGNORE) + `src/tube_scout/cli/reuse.py:688` (`_ensure_v5_or_graceful_exit` 호출) | `tests/contract/test_schema_v1_reuse_runs.py` (3 GREEN: v4 stamp + v5 stamp 적재 + 멱등성) | spec.md US1 acceptance 2-3 (runs 적재 + idempotent) | **PASS** |
| **FR-003** (`reuse status` graceful 3-path) | `834255a` `src/tube_scout/cli/reuse.py:688-704` (path a `MigrationPreconditionError`), `:702-718` (path c `sqlite3.OperationalError`), `:725-734` (path b `runs == 0`) | `tests/contract/test_reuse_status_graceful.py` (4 GREEN: 3 graceful + 1 regression) | `contracts/reuse-status-graceful.md` 3-path 매트릭스 정합 (exit 0 + Traceback 노출 0 + 안내 wording) | **PASS** |
| **FR-004** (격리 venv 재생성 atomic) | `73a0765` `src/tube_scout/services/isolated_venv.py:85-114` (`_venv_lock` flock) + `:117-160` (`_atomic_resync` .new → swap → .prev) + `ensure_asr_venv` / `ensure_embed_venv` 분기 | `tests/unit/test_isolated_venv_atomic.py` (3 GREEN: .prev 보존 / new 권위 / rollback) | spec.md Edge Cases "격리 venv 재생성 중간 fail" + FR-004 본문 | **PASS** |
| **SC-001** (zero-base end-to-end) | `46800f2`+`834255a` `tests/integration/test_zero_base_walkthrough.py::test_e2e_stream_a` (mock-runtime variant) GREEN | 동일 (Phase 5 embed + Phase 6 reuse status) | spec.md US1 Independent Test (Phase 1-6 exit 0 + raw traceback 0) | **PASS** (mock-runtime; T031 실 GPU 운영자 quickstart 잔존) |
| **SC-002** (doctor heavy-path probe) | `3f7ab1a` `src/tube_scout/cli/doctor.py:487-578` (`_check_asr_venv_heavy`) + `:581-679` (`_check_embed_venv_heavy`) + `_run_checks` 와이어링 | `tests/contract/test_doctor_heavy_path.py` (11 GREEN + 1 SKIP gpu) | spec.md US2 acceptance 1-2 + `contracts/doctor-heavy-path-probe.md` (PASS 행 + FAIL 행 wording + KINETO inject + timeout=10 + _run_checks 순서) | **PASS** |

**FR 추적률 6/6 = 100%** — 코드 surface, 테스트 surface, contract 문서 wording 3 축 정합 모두 검증.

---

## 회귀 매트릭스

Full pytest (excluding `tests/integration/test_zero_base_simulation.py`) on master `fbbdbcb` vs branch HEAD `2918c77`:

| Base (master `fbbdbcb`) | HEAD (`2918c77`) | Δ |
|---|---|---|
| 3228 pass / 59 fail / 21 skip / 38 deselected / 9 xfailed | 3230 pass / 57 fail / 21 skip / 38 deselected / 9 xfailed | **+2 pass / -2 fail (net)** |

### 베이스 대비 GREEN 전환 (21건, spec 022 의 의도 GREEN)

- `tests/contract/test_doctor_heavy_path.py` — 11 tests (spec 022 T018-T021)
- `tests/contract/test_embed_env_inject.py` — 2 tests (T004/T009)
- `tests/contract/test_reuse_status_graceful.py` — 3 tests (T006/T011-T013)
- `tests/contract/test_schema_v1_reuse_runs.py` — 3 tests (T005/T010-T011)
- `tests/integration/test_zero_base_walkthrough.py::test_e2e_stream_a` — 1 test (T008)
- `tests/unit/test_isolated_venv_atomic.py::test_force_resync_preserves_previous_venv_as_dot_prev` — 1 test (T007/T016)

(나머지 2 test_isolated_venv_atomic.py 테스트는 base 에서도 SKIP/xfail 였거나 호출 path 차이로 base 에서 이미 통과)

### 베이스 대비 RED 전환 (19건, 발견 회귀)

**모두 `tests/contract/test_reuse_analyze_cli_contract.py` 안 19 tests**:

```
test_no_new_pair_nc2_flag_forwarded_to_orchestrator
test_no_new_pair_nc2_without_since_is_silent_no_op
test_reuse_analyze_already_analyzed_message
test_reuse_analyze_emits_audit_record
test_reuse_analyze_exit_code_10_worker_terminated
test_reuse_analyze_exit_code_1_general_failure
test_reuse_analyze_exit_code_4_input_incomplete
test_reuse_analyze_stdout_summary_line_on_success
test_reuse_rebuild_accepts_all_analyze_options
test_reuse_rebuild_is_alias_for_analyze_force
test_reuse_status_filter_by_department_returns_subset
test_reuse_status_format_json_outputs_machine_readable
test_reuse_status_lists_runs_in_table_format
test_reuse_status_specific_run_id_shows_detail
test_reuse_status_unknown_run_id_exits_2
test_since_iso_date_with_time_component_parses
test_since_omitted_defaults_to_full_mode
test_since_option_activates_incremental_mode
test_since_propagates_to_orchestrator_audit_inputs
```

19/19 모두 동일 root cause: **T014** 가 `src/tube_scout/cli/reuse.py::analyze` 진입 직후 `migrate_to_v5(db_path)` 호출을 추가 → 본 contract test 의 fixture (`_make_department_dir`) 가 `content_reuse.db` 를 *빈 file* 로만 만들고 `migrate_to_v4` stamp 를 부재 → `MigrationPreconditionError` raise → exit 2.

샘플 실패 출력:
```
AssertionError: Success path must exit 0, got 2
output='Reuse schema is not yet at v5; run `tube-scout collect
ingest --department nursing` first, then re-run `tube-scout
reuse analyze`.\n'
```

### 본 wave 의 spec 022 직접 surface 검증

```
$ pytest tests/contract/test_embed_env_inject.py \
         tests/contract/test_schema_v1_reuse_runs.py \
         tests/contract/test_reuse_status_graceful.py \
         tests/contract/test_doctor_heavy_path.py \
         tests/unit/test_isolated_venv_atomic.py \
         tests/integration/test_zero_base_walkthrough.py -q --no-cov
24 passed, 1 skipped in 26.69s
```

24 GREEN + 1 SKIP (gpu marker on `test_e2e_stream_a_real`) — lead-message 의 "5 contract + 1 integration + 1 unit = 모두 GREEN + 1 SKIP" 정합. (실 카운트는 11 doctor + 2 embed + 3 schema + 4 graceful + 3 atomic + 1 integration = 24, lead-message 의 합계 표기가 단순 합)

---

## 발견 갭

### G-1 (CRITICAL): T014 가 19 contract test 회귀를 유발

- **회귀 surface**: `tests/contract/test_reuse_analyze_cli_contract.py` 19/27 tests
- **근원**: `src/tube_scout/cli/reuse.py:300-313` (analyze entry) 의 `migrate_to_v5(db_path)` 호출.
- **회귀 매커니즘**: 기존 contract test fixture (`_make_department_dir`) 는 *빈 `content_reuse.db` 파일* 만 만들고 `reuse_orchestrator.run_analyze` 만 mock — `migrate_to_v5` 의 precondition guard 가 v4 stamp 부재 검증을 추가하면서 즉시 exit 2 로 차단.
- **lead-message 의 developer-us1 보고와 갭**: developer 가 "0 신규 회귀" 라고 보고했으나, 실측은 **19 contract tests RED 전환**. Stream A 의 closure 조건 "신규 RED 0" 미충족.
- **권고 fix**:
  - Option A — `test_reuse_analyze_cli_contract.py` 의 fixture 를 갱신하여 `migrate_to_v4` (또는 `_schema_version` 직접 stamp) 호출 추가. *test-side stale only* 의 (B) 분류로 처리. CLAUDE.md feedback_test_pass_source_only 정합 — source 변경은 production 흐름 수정이고 spec.md FR-002 본문이 fresh-DB 의 v4 stamp 를 권위로 채택.
  - Option B — `_ensure_v5_or_graceful_exit` helper 를 `analyze` 도 동일 사용 (현재 `analyze` 는 raise / `status` 는 graceful 분리). 단 spec.md FR-003 본문이 *status 의* graceful 만 명시하므로 spec 정합 위해 Option A 가 더 정합.

(Phase 5 의 FR-005 41 RED 분류 영역에서 이 19건이 (B) test-side stale 로 추가 분류 가능 — 단 baseline 41 RED 와는 별 surface 라 명시 분류 필요.)

### G-2 (MINOR): SC-001 의 *실 GPU* 검증은 mock-runtime 으로만 closure

- `test_e2e_stream_a_real` 는 `pytest.mark.gpu` 로 SKIP, 실 GPU + Takeout archive 검증은 spec 022 T031 (운영자 quickstart) 의 영역으로 이양.
- Phase 3+4 의 책임 surface 외 — Phase 6 polish 단계에서 운영자 손 검증으로 닫힘 기대. acceptance 정합 측면에서 acceptable.

### G-3 (MINOR): T013 의 "0 runs" 메시지 wording

- `contracts/reuse-status-graceful.md` path (b) 의 wording 은 `[dim]reuse status: 0 runs for '<alias>'.[/dim]` (color = dim)
- 구현 `src/tube_scout/cli/reuse.py:725-734` 는 `_print_graceful` 호출 → `[yellow]…[/yellow]` 통일 (color = yellow)
- test (`test_status_graceful_on_zero_runs`) 가 lowercase `0 runs` substring 만 검증해 통과 — 단 contract spec 와 wording 갭 (dim vs yellow). minor cosmetic, blocking 아님.

---

## 다음 phase 진행 판정

**CONDITIONAL_PASS**

판정 사유:

1. **6/6 FR 의 코드 + 테스트 + acceptance scenarios 매핑 PASS** — FR-001, FR-002, FR-003, FR-004, SC-001, SC-002 모두 contract spec wording 과 정합.
2. **5 contract + 1 integration + 1 unit = 24 tests GREEN + 1 SKIP**, false GREEN 위험 없음 (mock 만이 아니라 실 sqlite3 + subprocess.run env 인자 capture 등 실 surface 검증).
3. **단 G-1 (CRITICAL) 19 contract test 회귀** 가 Stream A 의 "신규 RED 0" closure 조건과 명시 갭. **본 회귀 fix 없이는 Phase 6 polish 의 T028 (전체 pytest matrix Δ 측정) 통과 불가**. fix path 는 source 변경 영역이 아니라 test fixture 갱신 영역으로 작아 — 별 commit 1건 (4-5 라인 fixture 변경) 으로 closure 가능.

**Closure board 기록 항목**:

1. G-1 fix 우선 (Phase 5 진입 *전* 또는 Phase 5 carry-over 분류에 추가). Option A (test fixture 의 v4 stamp 추가) 권장.
2. G-2 는 T031 (운영자 quickstart) 에서 닫힘 기대.
3. G-3 cosmetic — `_print_graceful` 안 color 분기 (`status="dim"` parameter 추가) 또는 contract 문서 wording 갱신 — 별 polish commit. blocking 아님.

**다음 Phase 진행 권고**:

- **Phase 5 (FR-005 41 RED 분류) 진입 ALLOW** — single 회귀 source 로 격리되어 있고, 의도된 Phase 5 의 carry-over 분류 workflow 안에서 같이 처리 가능. 단 41 RED 분류 task 의 work plan 에 본 19건 추가 분류 명시 의무.
- **Phase 6 (Polish, T028 pytest matrix) 진입 BLOCK** — G-1 fix 완료 후만 진입.

---

## 검증 매트릭스 요약

| 검증 항목 | 방법 | 결과 |
|---|---|---|
| spec 022 active FR 6 매핑 | 코드 grep + test 매핑 + contract 문서 wording 비교 | 6/6 PASS |
| 본 wave 의 spec 022 직접 tests | `pytest tests/contract/test_{embed_env_inject,schema_v1_reuse_runs,reuse_status_graceful,doctor_heavy_path}.py tests/unit/test_isolated_venv_atomic.py tests/integration/test_zero_base_walkthrough.py` | 24 PASS + 1 SKIP |
| 전체 pytest matrix (Δ vs master `fbbdbcb`) | `pytest tests/ --no-cov --ignore=test_zero_base_simulation.py` 양쪽 실행 | Base: 3228 pass / 59 fail. HEAD: 3230 pass / 57 fail. 명시 회귀 19건 (1 source) + 명시 GREEN 21건. |
| Cross-Spec Boundaries 매핑 | spec.md B-1~B-8 검수 | Phase 3+4 surface 안: B-1 (격리 venv isolation) + B-2 (schema_version 권위) + B-3 (Rust worker 무수정) 영향 surface 모두 spec 정합. B-4~B-8 은 Stream B 영역 — 본 wave 외. |

---

## 참조

- spec: `/home/kjeong/localgit/tube-scout/specs/022-runtime-stability-vocab-cleanup/spec.md`
- tasks: `/home/kjeong/localgit/tube-scout/specs/022-runtime-stability-vocab-cleanup/tasks.md`
- contracts: `/home/kjeong/localgit/tube-scout/specs/022-runtime-stability-vocab-cleanup/contracts/{embed-wrapper-env-injection.md,reuse-status-graceful.md,doctor-heavy-path-probe.md}`
- zero-base baseline: `/home/kjeong/localgit/tube-scout/reports/spec021-zero-base-walkthrough.md`
- commits: `6775c37`, `fb0de15`, `f2c1016`, `46800f2`, `22a11b7`, `3f7ab1a`, `8083403`, `834255a`, `73a0765`, `2918c77`
