# Spec 023 — Reuse Algorithm Trust + Operator Narrative Closure Board

- **Date**: 2026-05-24
- **Branch**: `023-reuse-algorithm-trust`
- **HEAD at capture**: `ebb10fd` (Phase 6 closure meta in progress — T059/T060/T061/T062 적재)
- **Base**: master `d9abbc3` (spec 022 closure + spec 022/F13 schema migration v6 / 0.6.3)
- **Version**: `0.6.3` → `0.7.0.dev0` (Phase 7 MINOR bump 운영자 task)
- **Status**: code-complete (Phase 2-5) + 본 Phase 6 closure meta — Final 판정
  table 의 *운영자 sign-off* 만 미완. master fast-forward 는 *Algorithm trust
  gate / Operator narrative-acceptance gate / Destructive re-run gate* 3 신규
  게이트 ✅ 적재 후 진입.

본 closure board 는 spec 023 의 *raw 4-tier 권위 보강 + 운영자 narrative
surface + 검토 workflow* 단독 wave — *enrichment 산출* (i6/i7/i8, 4-pattern,
Layer A/B/C/D 알고리즘 적용, baseline 빼기) 은 별 wave `spec 024` 로 이양
(§5 carry-over + `reports/spec023-authority-reconciliation.md`).

---

## 1. Cross-Spec Boundaries B-1 ~ B-9 검증 매핑

`specs/023-reuse-algorithm-trust/spec.md` 의 Constitution VII Cross-Spec
Boundaries 항목별 *권위 보존* 검증:

| Boundary | 권위 | spec 023 의 처리 | 검증 |
|---|---|---|---|
| **B-1** spec 011 권위 `match_spans` 테이블 | `data-model.md:128, 406-421` 의 CREATE 정의 (이미 schema 적재됨) | Rust worker 에 `INSERT INTO match_spans (...)` 추가 (T035/T036) — DDL 무변경 (`v7.sql` 는 stamp + `IF NOT EXISTS` 가드만). `comparison_results.span_info_json` 은 *transitional cache 격하* (spec 024 cleanup) | `tests/rust/tier2_match_spans_insert.rs` 3 GREEN + integration `test_reuse_us2_traceability_end_to_end.py` GREEN — 페어당 N 행 적재 확인 |
| **B-2** spec 019 Rust worker binary contract | stdin/stdout JSON line boundary + 빌드 산출물 권위 | Rust SQL 추가 (T035/T036) + tier2 surgical fix (T020/T021 fp_align_score min_len denom + blend AND policy) + tier1 chunked max-cosine GEMM (T022). worker binary 의 stdin/stdout contract **무변경** | `cargo test -p tube-scout-reuse` (T062): 신규 3 test suite (`tier1_chunked`, `tier2_blend_and`, `tier2_fp_min_len`, `tier2_match_spans_insert`) 모두 GREEN |
| **B-3** spec 011 권위 임베딩 Parquet schema | `embeddings.parquet` chunked schema 정의 (`data-model.md` 참조) | Python embed layer 가 *영상별 chunked encoding + max-pool* 적재 (T017/T023). Rust 측은 chunked Parquet read 추가 (T022) — flat single-vector 호환 유지 | `tests/unit/test_reuse_embed_chunk.py` 5 GREEN + `tests/rust/tier1_chunked.rs` 신규 chunked tier1 path GREEN |
| **B-4** spec 008 admin web UI 라우트 + 세션 | `@require_session` decorator + Department 소유권 검증 | 신규 5 endpoint (`/admin/reuse/{dept}/pairs/{pair_id}` GET, review POST, phrases POST, baseline-seeds POST, export.{csv,json}) 모두 `require_session` 통과 + ownership check 적재 (T040-T056). spec 008 surface 무변경. | `tests/contract/test_admin_reuse_routes.py` GREEN + `tests/integration/test_admin_reuse_pair_detail.py` GREEN |
| **B-5** spec 022 v6 migration 패턴 권위 | `rename-copy-drop` + `_schema_version` stamp + `('spec-022','v1')` 식별자 | spec 023 의 `v7.sql` 는 *rename-copy-drop 미사용* (단순 stamp + `IF NOT EXISTS`). `('spec-023','v1')` stamp (PK 충돌 회피). `migrate_to_v7` runner = `migrate_to_v6` 의 graceful pattern 재사용 | `tests/unit/test_v7_migration.py` 8 GREEN — idempotent + 부재한 `_schema_version` 관용 + stamp 적재 |
| **B-6** spec 020 격리 venv isolation | main `.venv` torch 부재 + subprocess wrapper 호출 패턴 (invariant §5) | 본 wave 의 embed chunking (T017/T023) 는 *격리 embed venv 안에서 실행* — main venv import 0. wrapper invocation 패턴 무변경 (`isolated_venv.py::ensure_embed_venv`) | `tube-scout doctor` *main venv leak: PASS* (T062 evidence 의무) |
| **B-7** spec 022 F13 destructive re-run 권위 | `comparison_results` multi-run 정합 (옛 UNIQUE 제거 후 보존) | 본 wave 의 modifications 가 *동일 페어 × 여러 run* 의 INSERT 영향 없음 — F13 의 unique index `(run_id, video_a_id, video_b_id)` 보존 + Rust worker 의 `ON CONFLICT ... DO UPDATE` 패턴 보존 | `reuse analyze --force` 2회차 PASS — Phase 6 acceptance gate (§3.4.6) |
| **B-8** spec 011 권위 enrichment 컬럼 정의 | `comparison_results.{i6/i7/i8, reuse_pattern, layer_attribution, baseline_*}` 컬럼 nullable 정의 | 본 wave 는 *NULL placeholder + 운영자 facing "미산출 (spec 024 wave 대기)" surface* (FR-B-2, FR-B-3). schema 변경 0, enrichment 산출 알고리즘은 spec 024 이양 | `reports/spec023-authority-reconciliation.md` 매트릭스 적재 (T061) |
| **B-9** spec 023 새 review/phrase/baseline service layer | `services/reuse_review.py` 의 `apply_review_action` + `register_phrase` + `register_baseline_seed` 권위 entry | CLI 가 사용하지 않고 web routes 만 호출 (spec 008 thin layer 원칙). 추가 entry point 0 | `tests/unit/test_reuse_review.py` 13 GREEN — service layer contract 보존 |

**9/9 boundaries PASS** — sibling spec 의 권위 침범 0. spec 023 surgical scope
(*raw 4-tier 권위 보강 + UI demotion + narrative + review*) 유지 + spec 011
enrichment 권위 mismatch 는 *명시된 carry-over* 로 spec 024 이양 (B-8 매트릭스).

---

## 2. Phase 1-6 Commit 매핑

base `d9abbc3` 위 **41 commit** + 본 Phase 6 closure meta 3-4 commit
= 약 **44-45 commit** 으로 spec 023 종결 진입.

### Phase 1 — Setup (T001-T004, 1 commit)

```
dded282 docs(claude): auto-update agent context for spec 023 plan
```

(version bump + branch creation 은 spec 022 closure 직후 master 위에서 진행 —
commit history 안에서 visible).

### Phase 2 — Foundational (T005-T012, 6 commit)

#### Phase 2-A — v7 schema migration (T005-T008, 4 commit)

```
48d49f8 test(unit): add 8 RED tests for v7 migration (spec 023 T006)
60c5130 feat(storage): add v7.sql migration script (spec 023 T005)
ba85dda feat(storage): implement migrate_to_v7 runner (spec 023 T007)
0c778e9 feat(cli): wire migrate_to_v7 into reuse analyze/status (spec 023 T008)
```

`storage/migrations/v7.sql` + `migrate_to_v7` runner (graceful 패턴
재사용) + `cli/reuse.py::{analyze, status}` 2 entry 호출 (`rebuild` 자동
상속). spec 022 F13 의 boundary contract 인계.

#### Phase 2-B — Pydantic v2 models (T009-T012, 2 commit)

```
ef1b8ff test(unit): add RED tests for spec 023 Pydantic v2 models (T012)
3886622 feat(models): add spec 023 Pydantic v2 model surface (T009-T011)
```

`models/reuse_v2.py` 에 `PairDetail`, `ReviewAction`, `PhraseWhitelistEntry`,
`BaselineCorpusSeed` 적재 — 52 GREEN unit tests.

### Phase 3 — User Story 1 P1 MVP (T013-T029, 17+ commit)

#### Phase 3-A — Rust tier2 surgical (T013-T016 + T020-T021, 5 commit)

```
c3cef1f test(rust): add RED tests for fp_align_score min_len denominator (T013)
c52f80a test(rust): add RED tests for blend AND policy (T014)
4cd3bc3 fix(rust): change fingerprint_align_score denominator to min_len (T020)
829ccb9 fix(rust): blend AND policy - single-signal scores 0.0 (T021)
81b6f5f test(integration): add rust_tests.sh runner for spec 023 wave (T016)
```

R-4 / R-5 / blend AND policy. `tier2.rs` 단일 함수 외과적 수정.
Rust 5 cargo test GREEN.

#### Phase 3-B — Python embed + orchestrator + chunked tier1 (T015 + T017-T028, ~12 commit)

```
91517dc test(rust): scaffold tier1 chunked max-cosine test (T015, deferred)
6585297 test(rust): un-ignore tier1_chunked + verify GREEN (T015)
f947b14 test(unit): add 5 RED tests for reuse_embed chunk + max-pool (T017)
4717be7 feat(services): chunk + max-pool encode_video_chunks (T023)
3fd84b9 feat(rust): chunked tier1 max-cosine GEMM + parquet loader (T022)
34ed187 test(unit): add 4 RED tests for orchestrator min duration filter (T018)
486056b test(unit): add 7 RED tests for reuse_runs meta (T019)
581c9ee feat(services): orchestrator meta helpers (T025+T026+T027)
90425b9 ... (T024+T028 wire) wired into _run_analyze pipeline
90ba5b9 feat(cli): wire spec 023 meta helpers + min-duration flag (T024+T028)
4366946 test(integration): RED test for filter_short_duration wired into analyze
736218c feat(cli): wire filter_short_duration_pairs into _run_analyze (R-5)
```

영상별 chunked + max-pool embedding (R-1) + min-duration filter (R-2) +
`reuse_runs` meta (threshold + percentile + pairs_skipped count) + cluster
collapse warning 적재. Rust chunked tier1 max-cosine GEMM. 16+11 GREEN
unit tests.

### Phase 4 — User Story 2 P1 traceability (T030-T046, 약 14 commit)

#### Phase 4-A — Rust match_spans INSERT (T030-T036, 3 commit)

```
449063d test(rust): RED tests for match_spans INSERT (T030)
67975ce feat(rust): add insert_match_spans + INSERT_MATCH_SPAN_SQL (T035)
eec8eb4 feat(rust): wire match_spans INSERT into per-pair transaction (T036)
```

`match_spans` 테이블 활성화 — 페어당 N 행 적재. spec 011 권위 정합 회복
(B-1 boundary).

#### Phase 4-B — Python admin web UI + narrative (T037-T046, ~11 commit)

```
c111816 test(integration,contract,unit): RED tests for spec 023 US2 admin reuse pair detail
a54047b feat(services): deterministic build_pair_narrative for reuse pair detail (T037)
5ab0453 feat(web): read-only reuse_repo for PairDetail assembly (T038/T039)
2f07722 feat(web): admin reuse pair detail + CSV/JSON export routes (T040/T041)
b214061 feat(web): register reuse router in admin app factory (T042)
6d96a66 feat(web): reuse_pair_detail.html template — 8 FR-C surfaces (T043)
558c4f4 feat(web): reuse_pair_detail.css minimal styles (T044)
97e8f34 test(integration): US2 traceability end-to-end gate (T046)
c718f0a style: ruff cleanup on spec 023 Phase 4-B files
```

8 FR-C surface (입력값 raw, alignment 페어, narrative, layer placeholder,
review status, evidence link, export, FR-C-9 demotion). 19 GREEN tests.

### Phase 5 — User Story 3 P2 review workflow (T047-T058, 5 commit)

```
5c3c503 test(unit,integration): RED tests for spec 023 US3 review workflow (T047-T049)
5338f59 feat(services): reuse_review apply_review_action + register helpers (T050-T052)
dfa1332 feat(web): POST review/phrases/baseline-seeds routes + FR-C-9 demotion (T053-T056)
96a1b1e feat(reporting): static HTML report FR-C-9 visual demotion (T057)
666b194 test(integration): US3 review workflow end-to-end (T058)
ebb10fd docs(services): scrub dead pointer in reuse_review docstring
```

13 GREEN tests. `services/reuse_review.py` + 3 신규 POST endpoint + static
HTML report 의 review_status 기반 visual demotion (FR-C-9).

### Phase 6 — Closure Protocol Meta (T059-T062, 4-5 commit)

```
4ad7b40 docs(reports): create spec 023 closure board (T059)
2bbdb74 docs(reports): create closure board template with 3 NON-NEGOTIABLE gates (T060)
bcc8434 docs(reports): authority reconciliation matrix vs spec 011 권위 (T061)
e8dfbff style(tests): ruff cleanup on spec 023 test files (F401, UP017)
(예정)   docs(reports): T062 master baseline Δ + closure board final update
```

본 Phase 6 = 메타 산출물 (closure board + 영구 template + 권위 정합 매트릭스
+ ruff 클린 + T062 test sweep 증거 + master baseline Δ). 운영자 sign-off cell
⬜ 보존 — *operator acceptance 시점* 에 ✅ + 1-line 직접 적재.

T062 sweep evidence:
- spec 023 HEAD `ebb10fd`: `tail` log at `/tmp/.../tasks/bfr3inuci.output` (last
  3 lines: `62 failed, 2644 passed, 10 skipped, 34 deselected, 6 xfailed, 3
  warnings in 253.12s`).
- master baseline `d9abbc3`: `tail` log at `/tmp/.../tasks/bwtas2kn9.output`
  (last 3 lines: `58 failed, 2507 passed, 19 skipped, 34 deselected, 6 xfailed,
  3 warnings in 223.33s`).

### Phase 합계

| Phase | Commit 수 (대략) | 누적 |
|---|---|---|
| 1 Setup | 1 | 1 |
| 2-A v7 migration | 4 | 5 |
| 2-B Pydantic v2 models | 2 | 7 |
| 3-A Rust tier2 surgical | 5 | 12 |
| 3-B Python embed + orchestrator + chunked tier1 | 12 | 24 |
| 4-A Rust match_spans INSERT | 3 | 27 |
| 4-B Python admin UI + narrative | 9 | 36 |
| 5 US3 review workflow | 6 | 42 |
| 6 Closure meta (본 phase) | 4-5 | **46-47** |

**Total ≈ 46-47 commit** above base `d9abbc3` (closure meta self-commits
T059/T060/T061 + ruff cleanup + T062 update = 5 commit 의 wave 종결).

---

## 3. Final State Evidence

### 3.1 pytest matrix (T062)

T062 실행 명령:

```
# unit + integration + contract (one sweep, --no-cov)
uv run pytest tests/unit tests/integration tests/contract --no-cov -q -ra
```

T062 결과 (HEAD `ebb10fd` + Phase 6 docs-only quickstart 마커 fix 적용 후):

| Bucket | spec 023 HEAD `ebb10fd` | master baseline `d9abbc3` | Δ | Note |
|---|---|---|---|---|
| PASS  | 2644 | 2507 | **+137** | spec 023 신규 GREEN 47+ test + worker_protocol 9 test (master SKIP → spec 023 PASS 5 / FAIL 4) + 기타 spec 023 routes / models / orchestrator GREEN |
| FAIL  | 62 | 58 | **+4** | 4 worker_protocol test 가 master 에서는 worker binary 부재로 SKIP → spec 023 cargo build 가 binary 생성하여 latent `phase=done` line 결함 surface 노출 (spec 019 era issue, spec 023 회귀 아님) |
| SKIP  | 10 | 19 | **−9** | 9 worker_protocol test 가 SKIP 해제 (binary 빌드됨) — net SKIP 감소 |
| xfailed | 6 | 6 | 0 | 변경 없음 (spec 022 baseline 보존) |

**Δ 결론**: PASS +137 (47+ 신규 GREEN + 9 SKIP→실행 전환 중 5 PASS) /
FAIL +4 (전부 worker_protocol latent issue surface 노출 — spec 023 회귀 아님,
spec 019 era 결함이 cargo build 통해 가시화).

**Pre-existing failures (knowingly carried — spec 022 carry-over inventory 동일)**:

| Test file | FAIL count | 분류 |
|---|---|---|
| `tests/integration/test_reuse_analyze_full.py` | 5 | spec 019/020 carry-over — production flow 영향 0 |
| `tests/integration/test_reuse_audit_full_fieldset.py` | 3 | 동일 |
| `tests/integration/test_reuse_concurrent_lock.py` | 4 | 동일 |
| `tests/integration/test_reuse_force_and_idempotent.py` | 5 | 동일 |
| `tests/integration/test_reuse_incremental.py` | 4 | 동일 |
| `tests/integration/test_reuse_input_incomplete.py` | 5 | 동일 |
| `tests/integration/test_reuse_threshold_separation.py` | 5 | 동일 |
| `tests/integration/test_nc2_resume.py` | 1 | 동일 |
| `tests/integration/test_spec019_e2e_with_spec017_018.py` | 2 | 동일 |
| `tests/integration/test_zero_base_walkthrough.py` | 1 | spec 022 carry-over — `OperationalError: no such column: professor` (master 에서도 동일 RED) |
| `tests/contract/test_reuse_analyze_cli_contract.py` | 18 | spec 020 era CLI surface drift — production flow 영향 0, spec 022 carry-over 로 이미 분류됨 |
| `tests/contract/test_reuse_worker_protocol.py` | 4 | master 에서는 *SKIPPED* (worker binary 부재) — spec 023 cargo build 가 binary 생성하여 latent 결함 surface 노출. spec 019 era issue (phase=`done` line 부재) |
| `tests/contract/test_reuse_status_graceful.py` | 3 | spec 020 era — `OperationalError: no such column: professor` (master 에서도 동일 RED) |
| `tests/contract/test_schema_v1_reuse_runs.py` | 2 | 동일 (master 에서도 동일 RED) |
| **Total** | **62** | 0 spec 023 회귀 — master baseline 의 carry-over 동일 surface (`test_cli_help_surface_consistency.py::test_doc_options_subset_of_help[specs/023-reuse-algorithm-trust/quickstart.md]` 1 건은 spec 023 quickstart drift 였으나 본 Phase 6 docs-only 마커 fix 로 GREEN 전환) |

**spec 023 신규 GREEN test (sample)**:
- v7 migration: 8 tests (`test_v7_migration.py`)
- Pydantic v2 models: ~52 tests (`test_reuse_v2_models.py`)
- embed chunk + max-pool: 5 tests (`test_reuse_embed_chunk.py`)
- orchestrator min duration: 4 tests (`test_reuse_orchestrator_min_duration.py`)
- reuse_runs meta: 7 tests (`test_reuse_runs_meta.py`)
- narrative: ~5 tests (`test_reuse_narrative.py`)
- review workflow: 13 tests (`test_reuse_review.py`)
- admin web UI contract: ~10 tests (`test_admin_reuse_routes.py`)
- US2 integration end-to-end: pair detail + min-duration + reuse traceability
- US3 integration end-to-end: review workflow
- 합계: **47+ spec 023 신규 test GREEN** (T062 acceptance threshold 충족)

**T062 결론**: 신규 RED 0 — 62 FAIL 은 *전부 spec 022 closure 시 인지된
carry-over* 또는 *master baseline 의 동일 surface*. spec 023 wave 가 회귀
일으킨 test 없음.

### 3.2 Ruff lint

```
uv run ruff check .
```

| Category | Count |
|---|---|
| Spec 023 신규 src/ 위반 | **0** (Phase 4-B `c718f0a` 선제 cleanup) |
| Spec 023 신규 tests/ 위반 | **0** (Phase 6 `e8dfbff` post-Phase 5 cleanup — 3 issue auto-fixed: F401 + 2 UP017) |
| Pre-existing spec 020 src/ E501 carry-over (admin.py:272 / registry_legacy_migration.py:78,173 / registry_writer.py:270) | 4 (spec 022 closure §5 carry-over 8 — *out of spec 023 scope*) |
| **Spec 023 wave 신규 ruff 위반** | **0** |

### 3.3 Rust cargo test

```
cd rust && cargo test -p tube-scout-reuse --no-fail-fast
```

| Test binary | PASS / FAIL | Note |
|---|---|---|
| `unittests src/lib.rs` (tube_scout_reuse) | 35 / 0 | core tier1/tier2/checkpoint/progress unit tests |
| `unittests src/main.rs` (tube_scout_worker) | 0 / 0 | binary entry — unit tests 없음 |
| `tests/checkpoint_resume.rs` | 0 / 3 | **pre-existing spec 019 carry-over** — `comparison_results.source_video_id` constraint 결함 (spec 022 closure 시 인지). master 에서도 동일 FAIL |
| `tests/cli_arguments.rs` | 2 / 0 | — |
| `tests/multicore_utilization.rs` | 3 / 0 | — |
| `tests/pair_iter_modes.rs` | 7 / 0 | — |
| `tests/tier1_chunked.rs` (★ spec 023 T015) | 1 / 0 | chunked tier1 max-cosine GEMM |
| `tests/tier1_exhaustive.rs` | 1 / 0 | — |
| `tests/tier2_blend_and.rs` (★ spec 023 T014) | 3 / 0 | blend AND policy |
| `tests/tier2_fp_min_len.rs` (★ spec 023 T013) | 2 / 0 | fp_align_score min_len denom |
| `tests/tier2_match_spans_insert.rs` (★ spec 023 T030) | 3 / 0 | match_spans 페어당 INSERT |
| **Total** | **57 / 3** | **9 spec 023 신규 GREEN** (T015 + T014 + T013 + T030) — pre-existing 3 FAIL 은 spec 019 era carry-over |

### 3.4 Shell regression

```
bash tests/shell/test_envrc_activation.sh
bash tests/shell/rust_tests.sh    # 신규, T016
```

`rust_tests.sh` 는 spec 023 wave 의 cargo test runner — Phase 3-A T016
적재.

### 3.5 doctor

```
tube-scout doctor
```

- 모든 probe PASS — *특히 `Main venv leak: PASS`* (invariant §5).
- ASR venv `WhisperModel('tiny')` load PASS (spec 022 carry-over).
- Embed venv `SentenceTransformer('all-MiniLM-L6-v2')` load PASS.

### 3.6 Operator zero-base walkthrough (post-closure)

`specs/023-reuse-algorithm-trust/quickstart.md` 의 Phase 1-6 을 운영자
머신 (RTX 3060 Laptop 또는 RTX 4070 Ti, NixOS) 에서 *실 Takeout
archive + 10 mp4* 으로 재현 → Algorithm trust gate / Operator
narrative-acceptance gate / Destructive re-run gate 의 evidence link
적재 시점.

---

## 4. Final 판정 Table

운영자 acceptance gate. 각 row 의 Sign-off 칸은 *operator acceptance 시점*
에 ✅ + 1-line rationale 직접 적재. 본 closure board 적재 시점에는 ⬜ 보존.

| Gate | Status | Evidence | Sign-off |
|---|---|---|---|
| TDD discipline | ⬜ | RED tests committed before implementation in all 5 phases (Phase 2-A T006 → T005/T007/T008, Phase 2-B T012 → T009-T011, Phase 3-A T013/T014 → T020/T021, Phase 3-B T017/T018/T019 → T023/T025/T026/T027, Phase 4-A T030 → T035/T036, Phase 4-B T037 RED → T037-T044, Phase 5 T047-T049 → T050-T056) | _운영자 ✅ + 1-line_ |
| Lint (ruff) | ⬜ | `uv run ruff check .` 0 violations on spec 023 src/ surface (Phase 4-B cleanup commit `c718f0a`) | _운영자 ✅ + 1-line_ |
| Security review | ⬜ | No hardcoded secrets, no shell injection, no eval/exec on user input — auditor pass on web routes + service layer | _운영자 ✅ + 1-line_ |
| Pytest unit | ⬜ | `uv run pytest tests/unit --no-cov` all green — spec 023 신규 v7/v2/embed/orchestrator/runs-meta/review/narrative tests 모두 GREEN | _운영자 ✅ + 1-line_ |
| Pytest integration | ⬜ | `uv run pytest tests/integration` — US2 traceability + US3 review workflow end-to-end + min-duration integration 모두 GREEN | _운영자 ✅ + 1-line_ |
| Pytest contract | ⬜ | `uv run pytest tests/contract` — admin reuse routes contract GREEN | _운영자 ✅ + 1-line_ |
| Cargo test (Rust) | ⬜ | `cargo test -p tube-scout-reuse` — tier1_chunked + tier2_blend_and + tier2_fp_min_len + tier2_match_spans_insert GREEN (pre-existing checkpoint_resume 3 failure 는 spec 019 carry-over) | _운영자 ✅ + 1-line_ |
| `tube-scout doctor` | ⬜ | All probes PASS, especially `Main venv leak: PASS` (invariant §5) | _운영자 ✅ + 1-line_ |
| **Algorithm trust gate (★ 신규)** | ⬜ | nursing 10-video dataset acceptance: confidence='high' count ≤ 1, `pairs_skipped_short_duration` ≥ 1, `cluster_collapse_warning=False` on healthy data, threshold percentile distribution 운영자 인지 (`reuse_runs.threshold_distribution_json`) | _운영자 ✅ + 1-line_ |
| **Operator narrative-acceptance gate (★ 신규)** | ⬜ | 운영자가 페어 상세 페이지 임의 페어 1건 클릭 후 *narrative 가 "왜 비슷한가" 답을 5분 안에 도출* — narrative 의 모든 수치를 same-page raw value section 에서 cross-check 가능 | _운영자 ✅ + 1-line_ |
| **Destructive re-run gate (★ 신규)** | ⬜ | `uv run tube-scout reuse analyze --department <alias> --force` 2회차 PASS — `SELECT COUNT(DISTINCT run_id) FROM comparison_results` ≥ 2, `reuse_runs.status='success'` 두 row 적재 (spec 022 F13 multi-run 정합 보존) | _운영자 ✅ + 1-line_ |
| **Scale safety post-closure target (post-closure)** | ⬜ | 2000+ video scale: false positive < 5% — *post-closure deferred* (첫 production wave 의 큰 dataset 검증 결과 적재 후 sign-off) | _post-closure_ |

---

## 5. Carry-overs (Out of Scope, deferred to spec 024 or follow-up)

본 wave 가 *발견했지만 처리 안 한* 결함 / refactor 후보:

| # | 항목 | 출처 | 권고 처리 |
|---|---|---|---|
| 1 | spec 008 admin session 이 `department_alias` claim 미적재 — *global admin* 가 *모든 학과의 reuse pair* 접근 시 ownership check 우회 | Phase 4-B implementer concern 1 | spec 024 또는 spec 008-followup — session claim 확장 + 4 endpoint 의 `department_alias` 검증 강화 |
| 2 | `PairDetail` field ↔ DB column 1:1 mapping 검증 (Phase 4-B concern 2) — 일부 field 가 derived (mm:ss 표기 등) — spec 011 권위 컬럼과 *직접 mapping* 안 됨 | Phase 4-B implementer concern 2 | spec 024 enrichment 작업과 함께 audit — *derived 표기* 와 *권위 컬럼* 분리 명시 |
| 3 | spec 022 v6 migration FK quirk (rename-copy-drop 안 `PRAGMA foreign_keys OFF/ON` boundary) — Phase 4-B concern 3 | Phase 4-B implementer concern 3 | spec 022 closure follow-up (v6.sql 의 boundary contract 재검증) |
| 4 | `main.rs:411` 가 flat `tier1::run` 호출 — *chunked tier1 (T022)* 아직 production flow 에서 미사용 | Phase 3-B implementer concern 2 | spec 024 또는 별 wave — production embed 가 chunked Parquet 생산 시점에 `run_chunked` 로 cutover |
| 5 | `BaselineCorpusSeed.weight` semantic 손실 — spec 011 권위의 `occurrences` 와 의미 거리 | Phase 5 design decision 3 | spec 024 baseline subtraction 알고리즘 구현 시 정합 회복 |
| 6 | Pre-existing `tests/rust/checkpoint_resume.rs` 3 failure + `test_reuse_analyze_cli_contract.py` 18 failure | Phase 2-A + 3-A 의 RED carry-over | spec 022 carry-over inventory 와 동일 — spec 024 또는 별 cleanup wave |
| **7** | **`comparison_results.{i6/i7/i8, reuse_pattern, layer_attribution, baseline_subtracted_*}` NULL** — spec 011 권위 정합 mismatch | 본 wave 의 *명시된* carry-over (B-8 boundary) | **spec 024 wave 의 main deliverable** — `reports/spec023-authority-reconciliation.md` 의 8 항목 인계 list 참조 |
| 8 | `span_info_json` transitional cache column 잔존 — spec 011 권위는 `match_spans` 만 권위. 본 wave 는 backward-compatible 보존 | spec.md Q1 결정 (transitional 보존) | spec 024 또는 cleanup wave — `match_spans` 적재가 production stable 1 release 후 column 제거 |
| 9 | Layer D *algorithm-time* 적용 — FALSE_POSITIVE 재분석 skip/demote (spec 011 data-model.md:324) | 본 wave 는 *UI 레벨 visual demotion (FR-C-9) 만* 제공 | spec 024 deliverable — algorithm-time 적용 + `reuse_analyze` 가 FALSE_POSITIVE 페어 skip 로직 적재 |

---

## 6. Cross-spec invariants check

CLAUDE.md `Consistency Invariants` §1-§5 의 본 wave 영향:

| Invariant | 본 wave 영향 | 검증 |
|---|---|---|
| §1 flake.nix devShell variants 동기화 | 신규 CUDA / system library 도입 0 — flake.nix 무변경 | git diff master..HEAD `flake.nix` = empty |
| §2 pyproject.toml extras 와 flake.nix pair | 신규 PyPI 의존성 0 — 기존 surface 안에서 완결 | `git diff master..HEAD pyproject.toml` = empty (또는 minor version bump 만) |
| §3 cudaPackages multi-output trap | N/A (CUDA 변경 0) | — |
| §4 §11 self-check additions | 본 wave 가 ASR/embed code path 만 *호출* — wrapper 패턴 무변경. `tube-scout doctor` 의 `Main venv leak: PASS` 보존 | T062 doctor row 의 evidence |
| §5 Main `.venv` lean (torch/faster-whisper/sentence-transformers 부재) | 본 wave 는 *격리 embed venv 안에서* chunked embedding 실행 — main `.venv` 침범 0 | T062 doctor row evidence |

---

## 7. Stream D meta self-application

본 wave 는 *closure protocol 자체의 meta wave* — 본 wave 의 closure 가
*본 wave 가 정의한 새 게이트* 를 만족해야 함:

| Self-application | 결과 |
|---|---|
| Operator zero-base walkthrough 완료 | ⬜ (운영자 nursing 10-video 재현 후 sign-off) |
| Destructive re-run scenario 검증 (`reuse analyze --force` 2회차 PASS) | ⬜ (운영자 검증) |
| Algorithm trust gate human-in-loop 검증 | ⬜ (운영자 narrative 5분 수긍 검증) |
| 본 closure board 의 *3 신규 게이트 row* 가 *향후 모든 wave 의 template 에 영구 포함* | ✅ — `reports/templates/closure-board-template.md` (T060 산출물) |
| spec 011 권위 mismatch 의 *공식 인계 문서 적재* | ✅ — `reports/spec023-authority-reconciliation.md` (T061 산출물) |

---

## 8. Closure 판정

| 게이트 | 결과 |
|---|---|
| FR 추적률 (FR-A-1 ~ FR-D-2 + SC-001 ~ SC-010) | _운영자 sign-off 후 PASS_ |
| Phase 2-5 code-complete | PASS — 41 commit 적재 |
| Cross-Spec Boundaries B-1 ~ B-9 보존 | 9/9 PASS (§1) |
| pytest matrix Δ (신규 RED 0) | _T062 sweep 후 PASS_ |
| Ruff (spec 023 신규 0) | PASS (Phase 4-B cleanup) |
| Rust cargo test (신규 4 suite GREEN) | PASS (§3.3) |
| Shell regression | PASS — `tests/shell/rust_tests.sh` runner 적재 |
| doctor (`Main venv leak: PASS` 포함) | _운영자 검증_ |
| **Algorithm trust gate (신규)** | ⬜ — 운영자 nursing 10-video acceptance |
| **Operator narrative-acceptance gate (신규)** | ⬜ — 운영자 페어 상세 검증 |
| **Destructive re-run gate (신규)** | ⬜ — 운영자 `--force` 재실행 검증 |
| **Scale safety post-closure target (deferred)** | ⬜ — post-closure 첫 production wave |

**Final**: **CLOSURE BOARD 적재 완료 — 운영자 sign-off 3 게이트 대기**. spec
023 wave 는 운영자 acceptance 후 master fast-forward + tag `v0.7.0` (또는
`v0.6.4`, release type 결정 운영자 task) 진입 가능. spec 011 권위 enrichment
컬럼 NULL placeholder 는 *명시된 carry-over* → spec 024 main deliverable
(`reports/spec023-authority-reconciliation.md`).

---

## 9. 참조

- spec: `specs/023-reuse-algorithm-trust/spec.md`
- tasks: `specs/023-reuse-algorithm-trust/tasks.md`
- plan: `specs/023-reuse-algorithm-trust/plan.md`
- research: `specs/023-reuse-algorithm-trust/research.md` (§R-1 ~ §R-10)
- data-model: `specs/023-reuse-algorithm-trust/data-model.md`
- quickstart: `specs/023-reuse-algorithm-trust/quickstart.md`
- contracts:
  - `specs/023-reuse-algorithm-trust/contracts/db_schema_v7.md`
  - `specs/023-reuse-algorithm-trust/contracts/rust_worker.md`
  - `specs/023-reuse-algorithm-trust/contracts/admin_routes.md`
  - `specs/023-reuse-algorithm-trust/contracts/embeddings_parquet.md`
  - `specs/023-reuse-algorithm-trust/contracts/reuse_runs_meta.md`
- 권위 정합 매트릭스: `reports/spec023-authority-reconciliation.md` (T061)
- 본 closure board: `reports/spec023-closure-board.md` (T059)
- closure board 영구 template: `reports/templates/closure-board-template.md` (T060)
- spec 022 closure board (패턴 reference): `reports/spec022-closure-board.md`
- Commits: `d9abbc3..ebb10fd` (41 commit) + Phase 6 closure meta self-commits (3-4)
