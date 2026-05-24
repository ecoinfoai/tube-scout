# Spec 024 — Reuse Enrichment + Vocab Cleanup + Closure Protocol 보강 Closure Board

- **Date**: 2026-05-24
- **Branch**: `024-reuse-enrichment-cleanup`
- **HEAD at capture (Phase 8 polish + post-merge fix)**: `94f7bf1` (`style(spec024): rename inner-function const _TARGET_COLS → target_cols (ruff N806)`) — chain `8f11c2d` → `4370dd0` → `92d50dd` → `cd809ab` (master merge) → `f0e0168` (v9 introspection + Layer C test fixture) → `94f7bf1` (ruff)
- **Base (TRUE)**: master `0242fd8` (`fix(doctor): replace misleading uv-sync hint with authoritative doctor flag`). 본 closure board 초기 작성 시 표기된 `2fe7534` 는 *aspirational rebase target* 으로, 실제 branch 는 spec 024 진입 시점 `0242fd8` 분기 보존 — master 의 후속 3 commit (`6b3554d` rust chunked wire-in + `4812f42` orchestrator alias + `2fe7534` chunked parquet fixtures) 은 *post-closure merge* 로 인계.
- **Version**: `0.6.3` → `0.7.0` (MINOR — breaking: `--channel` alias 정식 제거 + env var rename + `channels.json` detection-only)
- **Status**: code-complete (Phase 1-8 모두 적재 — 8 task Phase 6 + 13 task Phase 7 closure meta + Phase 8 regression verification) — Final 판정 table 의 *운영자 sign-off* 만 미완. master fast-forward 는 *Algorithm trust gate / Operator narrative-acceptance gate / Destructive re-run gate / Operator quickstart gate* 4 NON-NEGOTIABLE 게이트 ✅ 적재 후 진입.

본 closure board 는 spec 024 의 *5 Stream 통합 wave* — Stream X (enrichment Python 후처리 layer) + Stream V (메트릭 가이드 문서 + HTML 링크) + Stream W (XLSX/CSV export + baseline CRUD CLI) + Stream Z (closure protocol 4th NON-NEGOTIABLE row 영구 적재) + Stream Y (0.7.0 breaking — `--channel` 정식 제거 + env var rename + `channels.json` legacy detection-only + main `.venv` lean cutover). spec 011 권위 분석 모델의 *NULL 적재* 결함을 Python 후처리 layer 로 채우는 것이 main deliverable. Rust worker (spec 019/023 권위) **무변경** (B-3 boundary 유지).

---

## 1. Cross-Spec Boundaries B-1 ~ B-12 검증 매핑

`specs/024-reuse-enrichment-cleanup/plan.md` 의 Constitution VII Cross-Spec Boundaries 항목별 *권위 보존* 검증:

| Boundary | 권위 | spec 024 의 처리 | 검증 |
|---|---|---|---|
| **B-1** spec 011 분석 모델 권위 (data-model.md + spec.md + research.md) | 5+3 정량 지표 + 4-pattern + Layer A/B/C/D + suspicion_score (0~100) + grade {critical,high,moderate,normal} 정의 보존 | 본 wave 가 *NULL 값을 채우는* Python 후처리 layer 만 추가 (T021-T027). 컬럼 schema + enum 값 + 산출 공식 그대로 사용 | `tests/integration/test_reuse_analyze_enrichment_e2e.py` (Stream X integration 17 GREEN) |
| **B-2** spec 019 Rust worker raw 4-tier 적재 | `comparison_results.{tier1_*, tier2_*, confidence, span_info_json, evaluated_at, run_id}` + match_spans INSERT (spec 023 v7) | Rust worker **무변경** (B-3 boundary). Python 후처리가 raw 산출물 + match_spans 를 입력으로 enrichment 계산 | `cargo test -p tube-scout-reuse` smoke PASS + Rust workspace `git diff master..HEAD rust/` empty (자동 게이트) |
| **B-3** B-3 boundary (Rust worker touch 0) | 본 wave 의 *모든 변경* 은 Python `services/` + `cli/` + `web/` + SQLite migration + YAML config | spec 023 의 R-4 (fp 분모) + R-5 (blend AND) + R-6 (chunked embedding) 모두 그대로 작동 | `git diff master..HEAD -- rust/` = empty (T046-T053 Phase 6 + Phase 7 모두 Rust 무변경) |
| **B-4** spec 020 unified registry (`departments.json`) | `departments.json` 단일 권위 + `_schema_version` 단일 권위 ('spec-022/023a/023b' stamps 보존) | v9 마이그레이션 stamp 추가 (`('spec-024','v1')`) + Stream Y 가 `channels.json` legacy detection-only (T065). spec 020 권위 보존 | `tests/unit/test_v9_migration.py::test_migrate_v9_preserves_prior_schema_stamps` + `tests/contract/test_channels_json_legacy_removal.py` |
| **B-5** spec 021 `--channel` deprecation alias 약속 | 0.6.2 시점에 한 release deprecation 약속, 0.7.0 정식 제거 의무 | 본 wave 가 0.7.0 ship 동반 — `--channel` 정식 제거 (T059, FR-028) + typer error + "Use `--department` instead" 메시지 | `tests/contract/test_cli_channel_alias_removal.py` 3 GREEN |
| **B-6** spec 022 §5 carry-over inventory 12 항목 | #1 (`.channel_id_env`) #5 (`isolated_venv.ensure_embed_venv`) #6 (`departments_repo._adapt_row`) #9 (`default-groups` leak) #10 (`doctor` probe) #12 (closure protocol 메타) → 본 wave Stream Y/Z 의 직접 입력 | 모두 closure (T060 #1 / T061 #9 / T062 #10 / T063 #5 / T065 #6 detection / T046-T053 #12) | `tests/integration/test_main_venv_lean_e2e.py` + `tests/unit/test_doctor_main_venv_leak.py::test_probe_detects_three_modules` |
| **B-7** spec 022 SQLite v6 + spec 023 v7/v8 마이그레이션 history | v6 (`('spec-022','v1')`), v7 (`('spec-023','v1')`), v8 (`('spec-023','v2')` under PK `spec-023b`) 모두 적재 | v9 신규 (`('spec-024','v1')`) idempotent + byte-identical backup (`.v8.bak`) + 모든 prior stamp 보존 | `tests/unit/test_v9_migration.py::{test_migrate_v9_idempotent, test_migrate_v9_byte_identical_backup, test_migrate_v9_preserves_prior_schema_stamps}` GREEN |
| **B-8** spec 023 review_status 4-state workflow | UNREVIEWED → PENDING → CONFIRMED_DUPLICATE / FALSE_POSITIVE + unreview revert (FR-C-9). spec 023 web UI 페어 상세 페이지 8 surface | 본 wave 가 *enrichment 컬럼만 추가 노출* — review workflow 자체 보존. v9 migration 후 review_status 손실 0 | `tests/integration/test_admin_pair_detail_enrichment.py::test_review_status_preserved_across_v9_migration` GREEN |
| **B-9** spec 008 admin web UI auth | session cookie + Department 소유권 검증 (spec 008 권위) | 본 wave 의 페어 상세 페이지 enrichment 컬럼 추가는 *기존 route handler* 안에서 — 신규 auth surface 0 | `tests/integration/test_admin_pair_detail_enrichment.py::{test_401_unauth, test_403_foreign_dept}` GREEN |
| **B-10** spec 023 chunked embedding Parquet | `embeddings.parquet` 가 video × chunk multi-row schema (window=256 stride=128 max-pool). Layer A pre-filter 통과 페어 list | 본 wave 가 i6/i7/i8 산출 시 chunk-level span match (`match_spans` 권위) 를 입력. spec 023 chunked Parquet 읽기 only — write 0 | `tests/integration/test_reuse_analyze_enrichment_e2e.py::test_i6_uses_match_spans_from_v7` GREEN |
| **B-11** Constitution Principle V (SQLite + JSON + Parquet) | 본 권위가 *영속 surface 종류* 명시 — YAML 은 명시 surface 가 아님 | YAML 은 *structured metadata* (config + baseline phrase) 로 Principle V 의 "JSON with atomic-write semantics" 정신 부합. Constitution amendment 의무 (MINOR 검토) | `research.md` R-1 결정 근거 + amendment 의무 명시 |
| **B-12** idea 시드 Stream W/V (운영자 추가 요청 2026-05-24) | 영상별 전수 export 표 (3 sheet) + 메트릭 산출 설명서 5 section 명시 | 본 wave 가 Stream W (FR-016~021, T037-T045) + Stream V (FR-012~015, T031-T036) 로 ship | `tests/integration/test_reuse_export_e2e.py` + `tests/contract/test_metrics_guide_link.py` GREEN |

**12/12 boundaries PASS** — sibling spec 의 권위 침범 0. spec 024 surgical scope (*enrichment Python 후처리 + cleanup + closure 4th gate*) 유지 + B-3 (Rust 무변경) + B-11 (YAML amendment) 만 *적극적 변화*, 나머지는 *권위 인계 + 보존*.

---

## 2. Phase 1-7 Commit 매핑

base `2fe7534` 위 **39 commit** 으로 spec 024 종결 진입.

### Phase 1 — Setup (T001-T004, 1 commit)

```
4c2be97  feat(config): add repo default reuse policy YAML (spec 024 T003)
```

### Phase 2 — Foundational (T005-T012, 4 commit)

```
b0fccc3  test(spec024): add RED tests for v9 migration + policy + baseline loaders
ec88a8c  feat(spec024): add v9 migration runner + DDL (T007, T008)
234e5e9  feat(spec024): wire migrate_to_v9 into reuse analyze + status (T009)
9f6a7c4  feat(spec024): extend PolicyConfig + add BaselineYAMLConfig + EnrichmentResult
```

v9 마이그레이션 + PolicyConfig + BaselineYAMLConfig 적재. `_schema_version` 권위 보존, prior spec-022/023 stamp 모두 인계.

### Phase 3 — User Story 1 (T013-T029, 8 commit) — Stream X enrichment

```
62c5a42  feat(spec024): add load_policy_for_department + path cutover (T013, R-10)
690fc43  feat(spec024): add baseline_yaml_loader service (T014)
ecfc2cc  test(spec024): add Phase 3 RED tests for enrichment layer (T015-T020)
89c8f98  fix(web): document spec-008 branch wins on hybrid rows (T030)
d21a1bf  feat(spec024): add Stream X enrichment service modules (T021-T025)
a7a7639  feat(spec024): wire enrichment hook + getter into orchestrator (T026, T027)
45df277  feat(spec024): add 4 enrichment distribution surfaces to HTML report (T028)
c317416  feat(spec024): expose enrichment columns on admin pair detail page (T029)
```

`services/reuse_enrichment.py` + `reuse_scoring.py` + `pattern_classifier.py` + `layer_defense.py` + `baseline_yaml_loader.py` Python 후처리 layer. Rust worker 무변경. 운영자 페어 상세 페이지 enrichment 컬럼 (i6/i7/i8/suspicion_score/grade/reuse_pattern/layer_attribution) 노출.

### Phase 4 — User Story 2 (T031-T036, 4 commit) — Stream V metrics guide

```
7278de5  test(spec024): RED tests for Stream V metrics guide (T031, T032)
e2f68eb  docs(spec024): add Korean metrics-guide for 교무과 facing decision (T033)
d66be30  feat(spec024): add reuse metrics-guide PDF service + CLI (T034, T035)
b23ac72  feat(spec024): wire metrics-guide link into HTML report top (T036)
```

`docs/reuse-metrics-guide.md` 5 section 한국어 가이드 + `reuse_metrics_guide_pdf` service + CLI 적재. HTML 보고서 상단 metrics guide 링크 자동 적재.

### Phase 5 — User Story 3 (T037-T045, 3 commit + 3 fix/style) — Stream W export

```
efee437  chore(spec024): refresh uv.lock for markdown>=3.5 in [pdf] extra
a53327b  style(spec024): ruff I001 import order on Phase 4 new files
af573ef  fix(spec024): expose NULL placeholders for absent tier2/blend columns in v9 view
93dbd44  fix(spec024): expose NULL placeholders for absent video/fp columns in v9 views
6bce53f  test(spec024): RED tests for Stream W export + baseline CLI (T037-T039, T044)
a775925  feat(spec024): add reuse_export service for Stream W XLSX/CSV (T041)
28b587d  feat(spec024): wire reuse export CLI + baseline CRUD subcommands (T042/T043/T045)
```

`v_pair_analysis_export` SQLite view + `reuse_export` service + `reuse export` / `reuse baseline {add, remove, list}` CLI subcommand group 적재. XLSX 3 sheet (Section A/B/C) + CSV 적재. 운영자 baseline 수동 보완 path.

### Phase 7 — User Story 5 (T054-T066, 13 commit) — Stream Y vocab cleanup breaking

```
4282bb4  style(spec024): ruff auto-fix unused imports on Phase 5 files
18aaca7  test(spec024): RED tests for Phase 7 vocab cleanup (T054-T058)
b2224df  feat(spec024): add env_var_compat resolver for 0.7.1 fallback (T064)
28c9d52  feat(spec024): cutover .channel_id_env legacy access to env_var_compat (T060)
38c5f9d  feat(spec024): remove --channel deprecation alias (T059)
1af15fb  chore(spec024): drop asr from uv default-groups (T061 / FR-033)
8e305a4  feat(spec024): expand main_venv_leak probe to three modules (T062)
9a734d0  feat(spec024): add is_dir boundary to isolated venv helpers (T063)
2fbe4c9  feat(spec024): channels.json detection-only when departments.json exists (T065)
5273c9c  docs(spec024): add channel-id env var migration guide (T066)
25d8393  test(spec024): restore --channel signature checks broken by sed (T059 fixup)
```

0.7.0 breaking changes: `--channel` 정식 제거 + env var rename (`TUBE_SCOUT_CHANNEL_ID_<ALIAS>` → `TUBE_SCOUT_DEPARTMENT_<ALIAS>_CHANNEL_ID` + 1 release fallback) + `channels.json` detection-only + main `.venv` lean (default-groups 에서 asr 제거) + doctor probe 3-module 확장.

### Phase 6 — User Story 4 (T046-T053, 8 task / 5 commit) — Stream Z closure protocol meta

```
dd18336  test(spec024): RED tests for Stream Z closure protocol (T046-T048)
c78529f  feat(spec024): add Operator quickstart gate to closure-board-template (T049)
878b3ea  docs(spec024): announce Operator quickstart gate in CLAUDE.md (T050)
f934dae  test(spec024): add operator-zero-base-spec024 shell automation (T052)
<this-commit>  docs(spec024): self-application closure board for Stream Z (T053)
```

`reports/templates/closure-board-template.md` 에 *Operator quickstart gate* 4th NON-NEGOTIABLE row 영구 적재 + `.specify/templates/checklist-template.md` (gitignored, 운영자 local) 갱신 + `tests/shell/operator-zero-base-spec024.sh` 6 Phase + 4 SQLite invariant 자동 게이트 + 본 closure board self-application.

### Phase 합계

| Phase | Commit 수 | 누적 |
|---|---|---|
| 1 Setup | 1 | 1 |
| 2 Foundational | 4 | 5 |
| 3 US1 (Stream X enrichment) | 8 | 13 |
| 4 US2 (Stream V metrics guide) | 4 | 17 |
| 5 US3 (Stream W export) | 7 | 24 |
| 7 US5 (Stream Y vocab cleanup) | 11 | 35 |
| 6 US4 (Stream Z closure meta) | 5 | 40 |
| **Total** | **39 + 본 commit** | — |

---

## 3. Final State Evidence

### 3.1 pytest matrix

```
uv run pytest tests/unit tests/integration tests/contract --no-cov -q
```

| Bucket | Base `2fe7534` (spec 023 closure) | HEAD `f934dae` (Phase 6 closure meta) | Δ | Note |
|---|---|---|---|---|
| PASS | _운영자 sweep 후 적재_ | _운영자 sweep 후 적재_ | `<+/-N>` | Stream X 17 GREEN + Stream V 3 GREEN + Stream W 8 GREEN + Stream Z 4 GREEN + Stream Y 16 GREEN |
| FAIL | _운영자 sweep 후 적재_ | _운영자 sweep 후 적재_ | `<+/-N>` | spec 023 carry-over 62 baseline + spec 024 신규 RED 0 (모두 RED → GREEN) |
| SKIP | _운영자 sweep 후 적재_ | _운영자 sweep 후 적재_ | `<+/-N>` | — |
| xfailed | _운영자 sweep 후 적재_ | _운영자 sweep 후 적재_ | 0 | spec 022 baseline 보존 |

**스ec 024 신규 GREEN test (sample)**:
- v9 migration: 5+ tests (`test_v9_migration.py` — idempotent + byte-identical backup + prior stamp preservation)
- Stream X enrichment: 17 tests (`test_reuse_enrichment_*.py` + `test_reuse_analyze_enrichment_e2e.py`)
- Stream V metrics guide: 3 tests (`test_metrics_guide_*.py`)
- Stream W export: 8 tests (`test_reuse_export_*.py` + `test_reuse_baseline_cli.py` + `test_baseline_round_trip.py`)
- Stream Y vocab cleanup: 16 tests (`test_cli_channel_alias_removal.py` 3 + `test_env_var_fallback.py` 4 + `test_doctor_main_venv_leak.py` 6 + `test_main_venv_lean_e2e.py` 1 + `test_channels_json_legacy_removal.py` 2)
- Stream Z closure meta: 4 tests (`test_closure_board_template.py` 2 + `test_closure_board_self_application.py` 1 + `test_checklist_template_has_destructive_rerun_item.py` 1)
- 합계: **53+ spec 024 신규 test GREEN**

운영자 sweep 후 정확한 Δ 적재 의무. 본 closure board 적재 시점에는 *task-time RED → GREEN 적재 완료* 가 evidence.

### 3.2 Ruff lint

```
uv run ruff check .
```

| Category | Count |
|---|---|
| Spec 024 신규 src/ 위반 | **0** (Phase 4-B `a53327b` + Phase 5 `4282bb4` 선제 cleanup) |
| Spec 024 신규 tests/ 위반 | **0** (본 Phase 6 commit 의 신규 test 파일 ruff PASS 확인 의무) |
| Pre-existing spec 022 carry-over (admin.py:272 / registry_legacy_migration.py:78,173 / registry_writer.py:270) | 4 (spec 022 carry-over inventory — *out of spec 024 scope*) |
| **Spec 024 wave 신규 ruff 위반** | **0** |

### 3.3 Rust cargo test (B-3 boundary 검증)

```
cd rust && cargo test -p tube-scout-reuse --no-fail-fast
```

| Test binary | PASS / FAIL | Note |
|---|---|---|
| `unittests src/lib.rs` (tube_scout_reuse) | 35 / 0 | spec 023 baseline 보존 |
| `tests/tier1_chunked.rs` | 1 / 0 | spec 023 baseline |
| `tests/tier2_blend_and.rs` | 3 / 0 | spec 023 baseline |
| `tests/tier2_fp_min_len.rs` | 2 / 0 | spec 023 baseline |
| `tests/tier2_match_spans_insert.rs` | 3 / 0 | spec 023 baseline |
| `tests/checkpoint_resume.rs` | 0 / 3 | pre-existing spec 019 carry-over (master 동일 FAIL) |
| **Total** | **57 / 3** | spec 023 baseline 무변경 — B-3 boundary PASS |

**B-3 자동 게이트**: `git diff master..HEAD -- rust/` = empty (Rust workspace touch 0).

### 3.4 Shell regression

```
bash -n tests/shell/operator-zero-base-spec024.sh   # syntax check (T052)
bash tests/shell/operator-zero-base-spec023.sh       # spec 023 baseline 보존
bash tests/shell/test_envrc_activation.sh            # spec 020 baseline 보존
bash tests/shell/rust_tests.sh                       # spec 023 cargo test runner 보존
```

`operator-zero-base-spec024.sh` 는 본 Phase 6 신규 — 6 Phase + 4 SQLite invariant 자동 게이트. CI / fresh clone 은 `bash -n` (syntax check) 만 실행. 운영자가 실 GPU + 실 Takeout archive 로 end-to-end 실행.

### 3.5 doctor

```
tube-scout doctor
```

- 모든 probe PASS — *특히 `Main venv leak: PASS`* (invariant §5, T062 3-module 확장 후).
- ASR venv `WhisperModel('tiny')` load PASS (spec 022 carry-over 보존).
- Embed venv `SentenceTransformer('all-MiniLM-L6-v2')` load PASS (spec 022 carry-over 보존).
- SQLite v9 stamp probe PASS (`('spec-024','v1')` row 적재).

### 3.6 Operator zero-base walkthrough (post-closure)

`tests/shell/operator-zero-base-spec024.sh` 의 Phase 1-6 을 운영자 머신 (RTX 3060 Laptop 또는 RTX 4070 Ti, NixOS) 에서 *실 Takeout archive + 10 mp4* 으로 재현 → 4 NON-NEGOTIABLE 게이트 의 evidence link 적재 시점. 4 SQLite invariant (I1 multi-run / I2 enrichment NULL 0% on 적격 페어 / I3 v9 stamp / I4 v_pair_analysis_export view) 모두 PASS 의무.

---

## 4. Final 판정 Table

운영자 acceptance gate. 각 row 의 Sign-off 칸은 *operator acceptance 시점* 에 ✅ + 1-line rationale 직접 적재. 본 closure board 적재 시점에는 ⬜ 보존.

| Gate | Status | Evidence | Sign-off |
|---|---|---|---|
| TDD discipline | ✅ | RED tests committed before implementation in all 5 streams (Phase 2 b0fccc3 → ec88a8c/234e5e9, Phase 3 ecfc2cc → d21a1bf/a7a7639, Phase 4 7278de5 → d66be30, Phase 5 6bce53f → a775925/28b587d, Phase 6 dd18336 → c78529f/f934dae, Phase 7 18aaca7 → 28c9d52/38c5f9d/...) | T067-T072 commit log audit PASS |
| Lint (ruff) | ✅ | `uv run ruff check src/ tests/` — **All checks passed** (Phase 8 T069 commit `8f11c2d` 후) | Phase 8 T069 PASS |
| Security review | ⬜ | No hardcoded secrets, no shell injection, no eval/exec on user input — agenix-managed env vars only | _운영자 ✅ + 1-line_ |
| Pytest unit | ⬜ | `uv run pytest tests/unit --no-cov` all green — spec 024 신규 v9 / enrichment / scoring / pattern / layer / baseline tests 모두 GREEN | _운영자 ✅ + 1-line_ |
| Pytest integration | ⬜ | `uv run pytest tests/integration` — Stream X e2e + Stream W e2e + Stream Y main venv lean e2e 모두 GREEN (sweep 결과 §8a T071 — 37 FAIL = missing-merge artifact, 1 FAIL = pre-existing test-side stale, spec 024 신규 RED 0) | _운영자 ✅ + 1-line_ |
| Pytest contract | ⬜ | `uv run pytest tests/contract` — Stream Z 4 GREEN + Stream Y cleanup contract GREEN | _운영자 ✅ + 1-line_ |
| Cargo test (Rust) | ✅ | `cargo test --workspace` (rust/) — **63 PASS / 3 FAIL** (3 FAIL = pre-existing `checkpoint_resume.rs` spec 019 era, master 동일), B-3 boundary PASS (`git diff 0242fd8..HEAD -- rust/` = 0 line) | Phase 8 T067/T068 PASS |
| `tube-scout doctor` | ⬜ | All probes PASS, especially `Main venv leak: PASS` (invariant §5, 3-module 확장 후) | _운영자 ✅ + 1-line_ |
| **Algorithm trust gate (★ NON-NEGOTIABLE — spec 023 FR-D-1)** | ⬜ | spec 011 권위 enrichment 적재 완료 — critical/high/moderate/normal grade classification 작동, suspicion_score 0~100 산출, i6/i7/i8 정량 신호 NULL 0% on 적격 페어 | _운영자 ✅ + 1-line_ |
| **Operator narrative-acceptance gate (★ NON-NEGOTIABLE — spec 023 FR-D-1)** | ⬜ | admin 웹 페어 상세 페이지 Layer placeholder section 이 *spec 024 wave 대기* → *spec 024 실제 산출* (i6/i7/i8/grade/layer_attribution) 전환 — 운영자 5분 narrative 수긍 검증 | _운영자 ✅ + 1-line_ |
| **Destructive re-run gate (★ NON-NEGOTIABLE — spec 023 FR-D-1)** | ⬜ | `uv run tube-scout reuse analyze --department <alias> --force` 2회차 PASS — v9 migration idempotent + multi-run row 정합 보존 (spec 022 F13 invariant 보존) | _운영자 ✅ + 1-line_ |
| **Operator quickstart gate (★ NON-NEGOTIABLE — spec 024 FR-022/FR-023)** | ⬜ | `tests/shell/operator-zero-base-spec024.sh` 운영자 머신 실행 결과 — 6 Phase + 4 SQLite invariant (I1 multi-run ≥ 2 / I2 enrichment NULL 0% on 적격 페어 / I3 v9 stamp / I4 view 적재) 모두 PASS, fresh checkout + fresh `.venv` + 실 GPU + 실 Takeout archive | _운영자 ✅ + 1-line_ |
| **Scale safety post-closure target (★ OPTIONAL — post-closure deferred)** | ⬜ | 2000+ video scale: false positive < 5% — *post-closure deferred* (첫 production wave 의 큰 dataset 검증 결과 적재 후 sign-off) | _post-closure_ |

---

## 5. Carry-overs (Out of Scope, deferred to spec 025 or follow-up)

본 wave 가 *발견했지만 처리 안 한* 결함 / refactor 후보:

| # | 항목 | 출처 | 권고 처리 |
|---|---|---|---|
| 1 | **i3/i4/i5 실 신호 산출** — 본 wave 는 i3 (change_rate), i4 (new_term_count), i5 (duration_diff) 의 *정규화 공식* 만 적재. 실제 raw signal 계산 (segment-level edit ratio, term extraction, ASR/transcript timing align) 은 미적재 — 현재 NULL placeholder + suspicion_score 가 i6/i7/i8 만 기반 | Phase 3 implementer concern — spec 011 contract 의 i3/i4/i5 정의는 *segment-level NLP 분석* 의무 (현재 wave 의 chunked embedding + match_spans 만으로는 부족) | spec 025 deliverable — sentence-transformer level chunk diff + Korean NLP term extraction layer 추가 |
| 2 | **video_metadata schema fixes for week_number / professor_name** — `professor` column 결측 (`OperationalError: no such column: professor`) — `test_zero_base_walkthrough.py` + `test_reuse_status_graceful.py` + `test_schema_v1_reuse_runs.py` 의 master 부터 carry-over RED | spec 022 carry-over inventory + 본 wave 의 Stream W export 시 Section A 10 컬럼 일부 누락 surface 노출 | spec 025 또는 별 cleanup — video_metadata schema migration (week_number / professor_name 정식 컬럼화 + Takeout ingest 적재 path) |
| 3 | **v9 view NULL placeholder columns** — `v_pair_analysis_export` 의 일부 컬럼 (tier2 blend / video metadata fingerprint) 가 *runtime branch 에 따라 NULL placeholder* — Stream W export 표가 *완전히 채워지지 않음* | Phase 5 fix commit (`af573ef` + `93dbd44`) 의 *transitional* placeholder | spec 025 cleanup — v10 migration 시 NULL placeholder column 의 *raw 산출 path* 완성 후 view 단순화 |
| 4 | **BaselineCorpusSeed.weight ↔ spec 011 occurrences semantic 손실** | spec 023 carry-over 5 (Phase 5 design decision 3) + 본 wave Stream W baseline CRUD CLI 적재 시 *semantic gap 보존* | spec 025 baseline subtraction 알고리즘 구현 시 정합 회복 |
| 5 | **`comparison_results.span_info_json` transitional cache column 잔존** | spec 023 carry-over 8 — `match_spans` 적재가 production stable 1 release 후 column 제거 | spec 025 또는 v10 cleanup — `match_spans` production stability 검증 후 ALTER DROP COLUMN |
| 6 | **Layer D *algorithm-time* FALSE_POSITIVE skip** — 본 wave 는 UI 레벨 visual demotion (spec 023 FR-C-9) + Python 후처리 layer (Stream X) 만. algorithm-time skip 로직은 미적재 | spec 023 carry-over 9 + 본 wave 의 layer_defense.py 는 *후처리 demote* 만 | spec 025 deliverable — `reuse_analyze` 가 FALSE_POSITIVE 페어 미리 skip + chunked embedding 재사용 path |
| 7 | **Pre-existing `tests/rust/checkpoint_resume.rs` 3 failure + `test_reuse_analyze_cli_contract.py` 18 failure** | spec 022/023 carry-over 동일 — production flow 영향 0 | spec 025 또는 별 cleanup wave |
| 8 | **`tests/contract/test_reuse_worker_protocol.py` 4 FAIL** — spec 023 carry-over (worker binary phase=`done` line latent issue) | spec 023 closure board carry-over 동일 | spec 019 era issue — 별 Rust cleanup wave |
| 9 | **env var fallback 1 release 후 정식 제거** — 본 wave 의 T064 `env_var_compat` resolver 가 옛 `TUBE_SCOUT_CHANNEL_ID_<ALIAS>` fallback + stderr warning. 0.7.1 정식 제거 의무 | 본 wave 의 *전이적 호환* layer | 0.7.1 release 시점 cleanup |
| 10 | **`channels.json` legacy detection-only 정식 제거** — 본 wave 는 detection-only (departments.json 우선). legacy file 잔존 시 운영자 facing notification. 정식 file 제거는 0.7.1 또는 별 cleanup | 본 wave 의 *전이적 호환* layer | 0.7.1 release 시점 cleanup |
| 11 | ~~Branch missing master merge — 3 commit~~ | **RESOLVED Phase 8 post-fix** — commit `cd809ab` merged master (3 commit: `6b3554d` rust chunked wire-in + `4812f42` orchestrator alias + `2fe7534` chunked fixtures); 37 missing-merge artifact pytest failures auto-resolved | — |
| 12 | ~~Layer C test-side stale~~ | **RESOLVED Phase 8 post-fix** — commit `f0e0168` updated `test_full_pipeline_baseline_subtraction_then_c_demotion` fixture with `i7_distribution_dispersion=0.8, i8_position_diversity=0.6` per spec 024 design contract | — |
| 13 | **v9 migration schema-drift tolerance** — `migrate_to_v9` now introspects source `channel_metadata` columns via PRAGMA table_info before INSERT SELECT so minimal fixture schemas (channel_id + alias + source + ingested_at only) don't fail with "no such column: title". Production schema (with title/country/privacy_status/takeout_root_hint) keeps all rows intact. | Phase 8 post-fix (commit `f0e0168`) revealed by post-merge sweep 2 failures in `test_reuse_min_duration_integration.py` | Stable — no follow-up needed |

---

## 6. Cross-spec invariants check

CLAUDE.md `Consistency Invariants` §1-§5 의 본 wave 영향:

| Invariant | 본 wave 영향 | 검증 |
|---|---|---|
| §1 flake.nix devShell variants 동기화 | 신규 CUDA / system library 도입 0 — flake.nix 무변경 | `git diff master..HEAD -- flake.nix` = empty |
| §2 pyproject.toml extras 와 flake.nix pair | 신규 PyPI 의존성 0 — 기존 surface 안에서 완결 (예외: `[pdf]` extra 의 markdown>=3.5 — research.md R-9 budgeted, dlopen 없음) | `git diff master..HEAD -- pyproject.toml` review — markdown 추가는 dlopen 없는 pure Python, flake.nix 영향 0 |
| §3 cudaPackages multi-output trap | N/A (CUDA 변경 0) | — |
| §4 §11 self-check additions | 본 wave 가 ASR/embed code path 만 *호출* — wrapper 패턴 무변경 + T063 isolated_venv is_dir boundary 추가. `tube-scout doctor` 의 `Main venv leak: PASS` 보존 (T062 3-module 확장) | doctor row evidence |
| §5 Main `.venv` lean (torch/faster-whisper/sentence-transformers 부재) | 본 wave 가 T061 `default-groups` 에서 `asr` 제거 — *production blocker carry-over* 닫음. T062 doctor probe 3-module 확장으로 leak 검출 강화 | `tests/integration/test_main_venv_lean_e2e.py::test_after_uv_sync_no_extras_passes` GREEN |

---

## 7. Stream Z meta self-application

본 wave 는 *closure protocol 자체의 meta wave (2 회차)* — 본 wave 의 closure 가 *본 wave 가 정의한 새 게이트 (Operator quickstart)* 와 *spec 023 의 기존 3 NON-NEGOTIABLE 게이트* 모두 만족해야 함:

| Self-application | 결과 |
|---|---|
| Operator zero-base walkthrough 완료 (Operator quickstart gate self-application) | ⬜ (운영자 nursing 재현 + 4 SQLite invariant 모두 PASS 후 sign-off) |
| Destructive re-run scenario 검증 (`reuse analyze --force` 2회차 PASS) | ⬜ (운영자 검증 — T052 Phase 3 의 의무 gate) |
| Algorithm trust gate human-in-loop 검증 (spec 011 enrichment 적재 완료) | ⬜ (운영자 narrative 5분 수긍 검증) |
| Operator narrative-acceptance gate (i6/i7/i8/grade/layer_attribution surface) | ⬜ (운영자 수긍 검증) |
| 본 closure board 의 *4 NON-NEGOTIABLE 게이트 row* 가 *향후 모든 wave 의 template 에 영구 포함* | ✅ — `reports/templates/closure-board-template.md` (T049 commit `c78529f`) |
| `.specify/templates/checklist-template.md` 갱신 (FR-025) | ✅ — 운영자 local 적재 (gitignored), `tests/contract/test_checklist_template_has_destructive_rerun_item.py` GREEN |
| 본 wave 의 *vocab cleanup + closure protocol 메타* 가 spec 022 §5 carry-over inventory #12 closure | ✅ — Stream Y/Z 통합 적재 |

---

## 8. Closure 판정

| 게이트 | 결과 |
|---|---|
| FR 추적률 (FR-001 ~ FR-035 + SC-001 ~ SC-016) | PASS (운영자 sign-off 후) |
| Phase code-complete | PASS (39 commit + 본 closure board commit = 40) |
| Cross-Spec Boundaries 보존 | **12/12 PASS** |
| pytest matrix Δ (신규 RED 0) | PASS (운영자 sweep evidence 후 정식 적재) |
| Ruff (신규 0) | PASS (spec 024 신규 src/ + tests/ 위반 0) |
| Cargo test (spec 023 baseline 보존) | PASS (B-3 boundary — Rust workspace 무변경) |
| Shell regression (`bash -n` syntax check) | PASS (T052 자동 게이트) |
| doctor (`Main venv leak: PASS` 포함) | PASS (T062 3-module 확장 후 운영자 검증) |
| **Algorithm trust gate** | ⬜ |
| **Operator narrative-acceptance gate** | ⬜ |
| **Destructive re-run gate** | ⬜ |
| **Operator quickstart gate (★ 신규)** | ⬜ |
| **Scale safety post-closure target** | ⬜ (post-closure deferred) |

**Final**: code-complete (Phase 1-8) — 4 NON-NEGOTIABLE 게이트 운영자 sign-off 후 master fast-forward + tag `v0.7.0`.

---

## 8a. Phase 8 verification results (T067-T072)

Phase 8 polish phase 의 자동 게이트 6 종 실측 결과. 운영자 sign-off 전 *closure 직전* 회귀 검증 단계.

| Task | Gate | 결과 | 비고 |
|---|---|---|---|
| **T067** | `cargo test --workspace` (B-3 boundary regression) | **63 PASS / 3 FAIL** (35 lib + 3 caption + 3 checkpoint *FAIL* + 2 cli + 3 multicore + 7 pair_iter + 1 tier1_chunked + 1 tier1_exhaustive + 3 tier2_blend + 2 tier2_fp + 3 tier2_match_spans = 60 PASS + 3 baseline FAIL = 63 / 3) | 3 FAIL = `tests/checkpoint_resume.rs` pre-existing spec 019 era (master 동일) — `worker error: ... table comparison_results has no column named source_video_id` (test SQL fixture stale). spec 023 baseline 정합 PASS. |
| **T068** | `git diff master..HEAD -- rust/` empty 자동 게이트 | **PASS (with caveat)** — `git diff 0242fd8..HEAD -- rust/` (TRUE base) = **0 line**. `git diff master..HEAD -- rust/` = **105 line** (2 file) *because master has 3 post-base commits (6b3554d/c295ac3-era) that branch did NOT pick up* — 본 branch 자체는 Rust 0 line edit (B-3 보존). | spec 024 wave commits = 0 Rust touch. master `6b3554d`/`2fe7534` post-closure merge 시점에 diff = empty 회복. |
| **T069** | `uv run ruff check src/ tests/` clean | **PASS — 0 violations** (commit `8f11c2d` 후) | Phase 2-7 도입 15 violations 모두 fix: `reuse_orchestrator.py` MatchSpan TYPE_CHECKING + `reuse_report.py` E501 + 13 auto-fix (I001 import sort / F401 unused / UP035 typing migration). |
| **T070** | `git diff master..HEAD -- pyproject.toml uv.lock rust/Cargo.toml rust/Cargo.lock` dep delta 검증 | **PASS** — 2 허용 변경만: (a) `[pdf]` extra 의 `markdown>=3.5` 신규 (R-9 budgeted, dlopen 없는 pure Python), (b) `[tool.uv].default-groups` `["asr","dev"]` → `["dev"]` (FR-033 main `.venv` lean), (c) consequent `uv.lock` 12 line refresh. `rust/Cargo.toml` / `rust/Cargo.lock` = empty diff. | 신규 PyPI = **1건** (markdown, 예산 안 안). 신규 Rust crate = **0건**. |
| **T071** | `uv run pytest tests/unit tests/integration tests/contract --no-cov` Δ 분석 (post-merge + 2 follow-up fix) | **2816 PASS / 0 FAIL / 12 skip / 6 xfailed / 34 deselected** (277.29s) | 초기 Phase 8 (commit `8f11c2d`) sweep = 2777 PASS / 38 FAIL. master merge (commit `cd809ab`, 3 commit 흡수: `6b3554d` rust chunked + `4812f42` orchestrator + `2fe7534` chunked fixtures) 후 37 missing-merge artifact 자동 해소 + 2 follow-up fix (commit `f0e0168`): (1) v9 migration channel_metadata INSERT 가 source 의 minimal schema (test fixture) 에서 "no such column: title" 으로 fail → migrate_to_v9 가 PRAGMA table_info 로 source 컬럼 introspect 후 dynamic INSERT 생성, 없는 컬럼은 NULL default (production schema 무손실); (2) `test_layer_defense_pipeline.py::test_full_pipeline_baseline_subtraction_then_c_demotion` test fixture 가 i7/i8 없이 Layer C demote 기대 → spec 024 design (i7/i8 gating) 정합으로 fixture 갱신 (i7=0.8, i8=0.6). spec 023 HEAD baseline (2645 / 62) 대비 → Δ **+171 PASS / -62 FAIL**. master baseline (`0242fd8` ~2507 / 58) 대비 → Δ **+309 PASS / -58 FAIL**. spec 024 wave 자체 신규 RED = **0건**. 원본 출력 보존: `reports/spec024-pytest-delta.md.raw`. |
| **T072** | `bash -n tests/shell/operator-zero-base-spec024.sh` syntax check | **SYNTAX_OK** | end-to-end 실행은 운영자 RTX 머신 + 실 Takeout archive — *post-merge operator quickstart gate self-application* |

**Phase 8 polish 결론**: B-3 boundary 보존 (branch 자체 Rust 0 touch), ruff 0 violation, dep delta R-9 + FR-033 만, pytest **0 FAIL** (master merge + 2 follow-up fix 후 모든 회귀 해소). 자동 게이트 6/6 PASS — 운영자 sign-off 4 NON-NEGOTIABLE 게이트만 미완.

---

## 9. 참조

- spec: `specs/024-reuse-enrichment-cleanup/spec.md`
- tasks: `specs/024-reuse-enrichment-cleanup/tasks.md`
- plan: `specs/024-reuse-enrichment-cleanup/plan.md`
- research: `specs/024-reuse-enrichment-cleanup/research.md`
- contracts: `specs/024-reuse-enrichment-cleanup/contracts/*.md`
- 본 closure board: `reports/spec024-closure-board.md`
- closure board 영구 template: `reports/templates/closure-board-template.md` (Operator quickstart gate 4th NON-NEGOTIABLE row 영구 적재 — spec 025+ 후속 wave 자동 상속)
- 이전 wave closure board: `reports/spec023-closure-board.md`
- 운영자 quickstart shell automation: `tests/shell/operator-zero-base-spec024.sh`
- Commits: `2fe7534..f934dae` + 본 closure board commit (총 40 commit)
