# Spec 022 — Production-runtime 안정화 (Stream A) Closure Board

- **Date**: 2026-05-23
- **Branch**: `022-runtime-stability-vocab-cleanup`
- **HEAD at capture**: `4e2ea0e` (Phase 6 + F10/F11/F12 + **F13 schema migration v6** — `comparison_results` legacy `UNIQUE(source_video_id, target_video_id)` 제거, multi-run 정합 완성)
- **Base**: master `fbbdbcb` (spec 021 zero-base walkthrough commit / 0.6.2)
- **Version**: `0.6.2` → `0.6.3` final
- **Status**: code-complete + F13 운영자 재검증 PASS. Master fast-forward
  + tag `v0.6.3` 는 운영자 승인 대기. 본 closure board §3.4.5/§3.4.6
  까지가 F13 까지 *완전 closure* 상태.

본 closure board 는 spec 022 Stream A 단독 — Stream B (FR-006~FR-011,
US3 noun-cleanup wave, 0.7.0 MINOR) 는 별 wave (spec 023 candidate)
로 이양 (FR-013 release timing 결정, §4 참조).

---

## 1. Cross-Spec Boundaries B-1 ~ B-8 검증 매핑

`specs/022-runtime-stability-vocab-cleanup/spec.md` 의 Constitution VII
Cross-Spec Boundaries 항목별 *권위 보존* 검증:

| Boundary | 권위 | spec 022 의 처리 | 검증 |
|---|---|---|---|
| **B-1** spec 020 F-3 (격리 venv isolation) | main `.venv` torch 부재 + subprocess wrapper 호출 패턴 | wrapper 호출 패턴 *무변경* (`isolated_venv.py::ensure_*_venv` 의 contract 보존), atomic 재생성 helper 추가만 (`_venv_lock` + `_atomic_resync`) | T028 final pytest 의 `test_main_venv_lean` doctor probe GREEN — main `.venv` 안에 torch / faster-whisper 부재 (invariant §5) |
| **B-2** spec 020 F-2 + spec 019 schema | `_schema_version` row 권위 + v4/v5 테이블 정의 | v4 stamp INSERT OR IGNORE 만 추가 (`content_db.py:1054-1062`), v5 migration 은 *idempotent* 호출 (`migrate_to_v5(db_path)` — 기존 `migrate_to_v5` 함수 무변경, 호출 surface 만 확장). **B-2 F13 amendment (2026-05-23)**: 새 `v6.sql` + `migrate_to_v6` 추가 — `comparison_results` 옛 spec 011 era `UNIQUE(source_video_id, target_video_id)` 제거 (rename-copy-drop, 43 column byte-identical 보존, 7 index 재생성, `('spec-022', 'v1')` stamp). spec 011/019 era 두 UNIQUE 공존이 *같은 페어 × 여러 run* 의 INSERT collision 유발 (Rust worker `ON CONFLICT(run_id, video_a_id, video_b_id)` 가 신 unique 만 catch). `cli/reuse.py::{analyze, status}` 2 entry 에 idempotent 호출 (`rebuild` 은 `analyze` 위임 — 자동 상속). v6 boundary contract: idempotent + 부재한 `_schema_version` 관용 + `.v5.bak` backup. | T028 의 `test_schema_v1_reuse_runs.py` 3 GREEN + 신규 `test_v6_migration.py` 8 GREEN — legacy UNIQUE 제거 + 43 row 보존 + 신 unique index 보존 + 멱등성 + 같은 페어 다른 run_id 공존 + 부재 `_schema_version` 관용 + `.v5.bak` byte-identical |
| **B-3** spec 019 Rust worker binary | `rust/crates/tube-scout-reuse` 빌드 산출물 + stdin/stdout JSON line boundary | **B-3 amendment (F12)**: 운영자 zero-base walkthrough 의 reuse-analyze phase 가 *Tier 1 45/45 완료 후 Tier 2 batch commit 시점* `comparison_results.source_video_id NOT NULL constraint failed` fail. root cause = spec 011/019 schema unification 미완료 (spec 020 `_schema_version` 권위 통합 시 *spec 011 NOT NULL 컬럼* + *spec 019 worker 컬럼* 모두 보존됐는데 worker 가 spec 019 컬럼만 채움). Rust SQL **1 commit** 적재 — `db.rs::INSERT_COMPARISON_RESULT` 의 placeholder 를 spec 011 컬럼에 mirror (`?2`/`?3` → source_video_id/video_a_id 양쪽, `?9` → evaluated_at/created_at, 그리고 `i1_hash_match=0`/`matching_mode='M-default'` 리터럴 default). **worker binary 의 spec 019 알고리즘 무변경** — persistence 호환 layer 만 widening. graceful UX 는 Python 측 `_ensure_v5_or_graceful_exit` 보존 | F12 fix 후 `uv run tube-scout reuse analyze --department nursing` PASS — run_id `25a1cc8e-…`, tier1 45/45 + tier2 45/45 (19s), 18 high + 27 medium + 0 low confidence, HTML 보고서 적재. `SELECT COUNT(*), COUNT(source_video_id), COUNT(video_a_id), COUNT(tier1_cosine_score), COUNT(tier2_evidence_score) FROM comparison_results` → 45/45/45/45/45 |
| **B-4** spec 021 0.6.2 deprecation 약속 | `--channel` deprecation alias body + `(deprecated, removed in 0.7.0)` 마커 | spec 022 active scope **외**. Stream B 가 0.7.0 시점에 deprecation alias 정식 제거 — spec 023 candidate | CLAUDE.md Recent Changes 0.6.2 entry 의 *Out of Scope (spec 022 후보)* 항목 보존 + 본 closure board §5 carry-over 명시 |
| **B-5** spec 011/013/017 DB reader | `channel_metadata.channel_id` 컬럼 reader | spec 022 active scope **외**. Stream B `youtube_channel_id` rename 시 reader 동반 갱신 — spec 023 candidate | git stat — `src/tube_scout/services/`, `src/tube_scout/storage/`, `src/tube_scout/reporting/` reader 의 channel_id read 흐름 무변경 |
| **B-6** spec 003/009 agenix env var | `TUBE_SCOUT_CHANNEL_ID_<ALIAS>` 변수명 | spec 022 active scope **외**. Stream B 가 `TUBE_SCOUT_YOUTUBE_CHANNEL_ID_<ALIAS>` rename + 한 release alias — spec 023 candidate | 환경변수 surface 무변경 — `docs/onboarding.md`, `docs/migration-channel-to-department.md` 의 0.6.3 자리 보존 |
| **B-7** spec 021 FR-008 자동 정합 게이트 | `tests/contract/test_cli_help_surface_consistency.py` + 검증 surface | 본 wave 의 *추가 변경 없음* — 게이트 코드 보강 (US2 acceptance 3) 는 Stream B 이양. 단 본 wave 가 자동 게이트 *통과* 의무 — quickstart.md / scripts 의 spec 022 신규 명령 (예: `reuse status`) 이 게이트에 등록 필요 | T028 의 `test_cli_help_surface_consistency.py` GREEN — 24 spec 022 surface tests 안에 포함 |
| **B-8** zero-base walkthrough 보고서 | `reports/spec021-zero-base-walkthrough.md` (304 라인) | 본 spec 022 가 ZB-1 / ZB-2 결함 fix path 의 진입 입력으로 채택 (spec.md plan.md 의 Q1-Q3 결정 본문 인용) | git log: 본 branch 의 모든 commit 이 `fbbdbcb` (zero-base walkthrough commit) 위로 올라옴 — 27 commit |

**8/8 boundaries PASS** — sibling spec 의 권위 침범 *최소화* (B-3 의 1 commit
amendment 명시). spec 022 surgical scope (production-runtime 차단 해소) 유지
+ 운영자 zero-base walkthrough 의 실측 carry-over (F11/F12) 정직히 closure.

---

## 2. Phase 1-6 Commit 매핑

base `fbbdbcb` 위 **27 commit** 으로 spec 022 Stream A 종결.

### Phase 1 — Setup (T001, 2 commit)

```
6775c37 chore(release): bump 0.6.2 → 0.6.3.dev0 (spec 022 T001)
fb0de15 chore(release): bump version to 0.6.3.dev0 (spec 022 Stream A T001)
```

### Phase 2 — Foundational (T002-T003, 1 commit)

```
46800f2 test(integration): RED — zero-base walkthrough scaffold (spec 022 T002-T003)
```

E2E test scaffold (`tests/integration/test_zero_base_walkthrough.py`) +
conftest spec 022 fixtures.

### Phase 3 — User Story 1 P1 MVP (T004-T017, 4 commit)

```
22a11b7 test(contract): RED — US1 5 tests for ZB-1/ZB-2/atomic (spec 022 T004-T008)
8083403 feat(cli): inject KINETO_DISABLE_CPU_BACKEND for embed wrapper (spec 022 T009)
834255a feat(reuse,storage): stamp spec-013 + graceful v5 auto-migrate (spec 022 T010-T014)
73a0765 feat(services): atomic isolated-venv recreation with .prev (spec 022 T015-T016)
```

ZB-1 KINETO env inject + ZB-2 schema_version stamp + graceful UX 3-path
+ atomic 격리 venv 재생성 + `.prev` rollback.

### Phase 4 — User Story 2 P2 doctor heavy-path probe (T018-T021, 2 commit)

```
f2c1016 test(contract): RED — doctor heavy-path probe (spec 022 T018)
3f7ab1a feat(cli): doctor heavy-path probe (spec 022 T019-T021)
```

ASR venv `WhisperModel('tiny')` + Embed venv
`SentenceTransformer('all-MiniLM-L6-v2')` subprocess load + timeout=10s
+ recovery 안내 wording.

### Phase 4.5 — Phase 3+4 G-1 fix (regression closure, 2 commit)

```
2918c77 fix(storage): guard _schema_version stamp on legacy v3-only fixtures (spec 022 T010 follow-up)
299b25b fix(test): stamp _schema_version v4 in reuse_analyze fixture (spec 022 G-1)
```

pair-programmer review (`reports/spec022-phase3-4-review.md`) 의
CONDITIONAL_PASS 갭 G-1 — `test_reuse_analyze_cli_contract.py` 19 RED
회귀 — closure (test fixture 측 v4 stamp 추가만, source 무변경).

### Phase 5 — FR-005 48 RED carry-over triage (T022-T025, 10 commit)

```
57f494b docs(reports): spec 022 hand-off (2026-05-23 session 종결, Phase 3+4 closure)
26b3a2f docs(reports): spec 022 Phase 5 — 48 RED carry-over classification (T022)
02e38ac test(contract,unit): resolve absolute tube-scout path in subprocess helper          [F1 17 tests]
103348f test(adversary,integration): conform stub alias/channel_id to spec 020 patterns      [F2 9 tests]
306c64d test(adversary): isolate TUBE_SCOUT_CONFIG_DIR per test for load_registry            [F3 6 tests]
f839b51 test(integration): add --channel-id to spec 020 admin add-department invocations     [F4 8 tests]
cf8985c test(adversary): pre-seed departments.json for spec 020 migration test               [F5 1 test]
92336c7 test(contract): include reuse_analyze in STAGE_FIELDNAMES expectation                [F6 1 test]
db0e243 test(integration): patch transcribe_via_isolated_venv for process-audio pipeline     [F7 1 test]
e0fc7da test(integration): clean sys.modules['faster_whisper'] before wrapper purity assert  [F8 1 test]
e3eb4b1 test(conftest): isolate TUBE_SCOUT_CONFIG_DIR + pre-seed unified registry            [conftest cross-cutting]
```

T022 분류 = A=0 / **B=48** / C=0 — 모두 spec 017/018/019/020 cutover
drift 의 test-side stale. 9 commit (F1~F9 + conftest) 으로 48 GREEN
전환. T023/T025 closed N/A (empty bucket).

### Phase 5.5 — F4 production gap escalation (1 commit)

```
e028cac fix(web): adapt spec 020 row shape in DepartmentsRepo._load_from_disk
```

T024 wave 중 *추가 발견* A-category 결함 — `web/repo/departments_repo.py`
의 spec 008 `Department` 와 spec 020 `DepartmentEntry` shape 불일치로
web dropdown 차단. read-boundary adapter (`_adapt_row`) 적재 + 새
regression test 2건 + xfail marker 제거. **단 1 file 변경** (src/),
TDD RED → GREEN cycle 준수, scope creep 0.

### Phase 6 — Polish + 운영자 zero-base walkthrough carry-over (T026-T032 + F10/F11/F12, 8 commit)

```
c27da79 chore(release): bump 0.6.3.dev0 -> 0.6.3 final (spec 022 T026)
4927832 style(tests): drop unused imports + sort imports for spec 022 wave (T030)
36d59cb docs(claude): add 0.6.3 spec 022 Stream A closure entry to Recent Changes (T027)
cffaced test(adversary): spec 022 robustness matrix — 14 personas / 60 scenarios (spec 022)
2da5409 test(integration): align test_step_commands expected with integration-gate.sh:225 (spec 022 F10)
b5d5034 docs(reports): update T022 + closure board for F10 49th carry-over (spec 022)
e276990 fix(services): invoke isolated venv python directly, drop uv-run wrap (spec 022 F11)
cbb57ea fix(rust,worker): bind spec 011 NOT NULL columns in INSERT_COMPARISON_RESULT (spec 022 F12)
```

운영자 zero-base walkthrough 실측 단계에서 *unit/mock test 가 못
잡은 결함* 3건 추가 closure:

- **F10**: `--ignore=test_zero_base_simulation.py` 옵션으로 baseline 에
  누락. base 에 이미 RED 였음 (spec 022 회귀 아님). expected argv 갱신.
- **F11**: `invoke_wrapper` 의 `uv run --project` wrapping 이 main `.venv`
  활성화로 sentence-transformers ImportError 유발. 격리 venv python
  직접 호출 패턴 (`[venv_python, "-m", module]`) 으로 변경 — doctor
  heavy-path probe 의 검증된 패턴과 동일. *spec 011 era 의 design 결함*
  이 test 자물쇠 (`cmd[0] == "uv"`) 로 보호되어 후속 wave 가 위에 빌드
  한 ironic 한 결함.
- **F12**: Rust worker 가 spec 019 컬럼만 INSERT — spec 011 NOT NULL
  컬럼 (`source_video_id`/`target_video_id`/`i1_hash_match`/`created_at`/
  `matching_mode`) 미충족. spec 011/019 schema unification 의 spec 020
  closure 시 carry-over. Rust SQL 1 commit 적재 (B-3 amendment).

세 결함 모두 *closure 시 unit + adversary mock 만 검증* 의 한계가
*실 GPU + 실 archive operator walkthrough* 에서 노출 — closure board
의 검증 매트릭스 안 *T031 operator quickstart* 가 *실 의미* (산출물
검증 게이트) 임을 증명한 사례.

T028 final pytest matrix 직접 실행 (no commit, evidence in §3.1).
T029 shell regression 6/6 PASS (no commit).
T031 — operator-side, deferred.

### Phase 7 — F13 schema migration v6 (post-Phase 6 carry-over closure, 4 commit)

```
7a6c3d1 feat(storage): add v6 migration removing legacy comparison_results UNIQUE (spec 022 F13)
f4d733f feat(cli): wire migrate_to_v6 into reuse analyze and status (spec 022 F13)
91d92cf test(unit): v6 migration removes legacy UNIQUE + idempotent (spec 022 F13)
4e2ea0e fix(storage): tighten migrate_to_v6 boundary + add .v5.bak (F13)
```

F12 closure 직후 운영자 `reuse analyze --department nursing --force` *재실행*
시 `status='failed' reason='unknown_exit'` 발견 — `comparison_results` 의
*spec 011 era table-level UNIQUE* (`source_video_id, target_video_id`) 와
*spec 019 era partial unique index* (`run_id, video_a_id, video_b_id`) 가
동시 존재. Rust worker 의 `ON CONFLICT(run_id, video_a_id, video_b_id) DO
UPDATE` 가 *신 unique 만* catch — 같은 페어의 두 번째 run INSERT 가 옛
UNIQUE collision → unhandled → status='failed'. **첫 PASS run 이 작동했던
이유**: fresh DB 였기 때문에 옛 row 없음 → 충돌 없음.

fix: 신규 `v6.sql` (rename-copy-drop 패턴, 43 column byte-identical 보존,
7 index 재생성) + `migrate_to_v6` runner (idempotent + 부재한
`_schema_version` 관용 + `.v5.bak` backup) + `cli/reuse.py::{analyze,
status}` 2 entry 호출 (`rebuild` 은 `analyze` 위임으로 자동 상속) +
`content_db.py::_SCHEMA_SQL` 의 옛 UNIQUE line 제거 (fresh DB 보호) + 8
unit test (RED → GREEN, 그 중 critical 회귀 test:
`test_migrate_v6_allows_same_pair_different_runs`). 운영자 재검증 PASS
(§3.4.6).

**spec name 결정**: hand-off plan 초안의 `('spec-019', 'v6')` stamp 는
`_schema_version` 의 single-col `spec TEXT PRIMARY KEY` 와 PK 충돌 → silent
ignore → idempotent check 영원히 fail. 대신 `('spec-022', 'v1')` 사용 —
spec 022 의 schema migration 임을 의미적으로 명시 + PK 충돌 회피.

### Phase 합계

| Phase | Commit 수 | 누적 |
|---|---|---|
| 1 Setup | 2 | 2 |
| 2 Foundational | 1 | 3 |
| 3 US1 MVP | 4 | 7 |
| 4 US2 doctor probe | 2 | 9 |
| 4.5 G-1 fix | 2 | 11 |
| 5 carry-over triage | 10 | 21 |
| 5.5 F4 escalation | 1 | 22 |
| 6 Polish | 5 (incl. F10) | 27 |
| (auditor — 0 commit) | 0 | 27 |
| (adversary — 1 commit, Phase 6 슬롯) | (already counted above) | — |
| (F11 services 1 commit, F12 rust SQL 1 commit, docs/handoff 2 commit) | 4 | 31 |
| (closure-board T032 자체 commit) | 1 | 32 |
| **7 F13 schema migration v6** | 4 | **36** |
| (본 F13 closure board update — self-commit) | 1 | **37** |

**Total: 37 commit** above base `fbbdbcb` (직선, F13 closure 도달).

---

## 3. Final State Evidence

### 3.1 pytest matrix (T028, 정직한 진실 매트릭스)

```
# closure 세션이 처음 사용한 매트릭스 (--ignore 옵션 사용, surface 일부 누락):
.venv/bin/pytest tests/ -q --no-cov \
  --ignore=tests/integration/test_zero_base_simulation.py \
  --ignore=tests/integration/test_caption_acquisition_e2e.py
# Base fbbdbcb:  3243 passed,  48 failed, 17 skipped, 38 deselected,  9 xfailed
# HEAD cffaced: 3293 passed,   0 failed, 17 skipped, 38 deselected,  9 xfailed

# 운영자 직접 검증 (uv run pytest, 권위) — F10 49 번째 carry-over 발견 후:
uv run pytest tests/ -q
# HEAD cffaced: 3360 passed,   1 failed, 17 skipped, 38 deselected,  9 xfailed (49 번째 RED, F10)
# HEAD 2da5409: 3361 passed,   0 failed, 17 skipped, 38 deselected,  9 xfailed (F10 fix 적재 후)
```

**Δ from base → spec 022 HEAD `2da5409`** (`uv run pytest`, --ignore 옵션 없이):

| Bucket | Base `fbbdbcb` | Spec 022 HEAD `2da5409` | Δ |
|---|---|---|---|
| PASS  | 3243 + 8 (test_zero_base_simulation 의 PASS 8) ≈ 3251 | 3361 | **+110** |
| FAIL  | 48 + 1 (F10 49 번째) = **49** | **0** | **−49** |
| SKIP  | 17 | 17 | 0 |
| xfailed | 9 | 9 | 0 |

**투명성 노트**: 본 closure 의 초안은 `--ignore=test_zero_base_simulation.py`
옵션 사용해 spec 022 wave 가 *지표상* `0 FAIL` 로 보였으나, 운영자가
`uv run pytest` 권위 환경에서 실행 시 F10 49 번째 carry-over 발견. 이는
**spec 022 wave 가 회귀 일으킨 결함 아님** — base `fbbdbcb` 시점에 이미
RED (단 mask 되어 있던) carry-over. 즉시 fix 후 진실 매트릭스 0 FAIL 달성.

추가 acceptance:
- T024 의 9 commit 가족별 검증 — 모든 family 의 test subset GREEN 전환.
- F4 fix 후 `test_add_department_via_cli_refreshes_jobs_new_dropdown` GREEN (xfail removed).
- F10 fix 후 `test_step_commands_match_quickstart_byte_for_byte` GREEN — `scripts/integration-gate.sh:225` 권위 정합.
- adversary 의 14 file / 60 scenarios 모두 GREEN, 0 RED.

### 3.2 Ruff lint (T030)

```
uv run ruff check src/ tests/
# All checks passed!  (on the 6 src files + 4 spec 022 test files)
# 4 E501 long-line carry-over: src/{cli/admin.py:272,
#   services/registry_legacy_migration.py:78,173, registry_writer.py:270}
#   — spec 020 surface, preserved per spec 022 plan.
```

Spec 022 wave 신규 ruff error: **0**.

### 3.3 Shell regression (T029)

```
$ bash tests/shell/test_envrc_activation.sh
PASS: 1. absent
PASS: 2. commented (only '# use flake' line)
PASS: 3. env-only ('export FOO=bar')
PASS: 4. default-flake ('use flake')
PASS: 5. GPU-flake ('use flake .#gpu')
PASS: 6. opt-out (TUBE_SCOUT_NO_FLAKE=1 with active GPU local)
===== 6 passed, 0 failed =====
```

spec 020 Companion Work 6/6 PASS **보존**.

### 3.4 Auditor (보안/타입/독스트링 전수검사)

`subagent_type=auditor` 가 spec 022 의 6 src/ 파일 (`cli/content.py`,
`cli/doctor.py`, `cli/reuse.py`, `services/isolated_venv.py`,
`storage/content_db.py`, `web/repo/departments_repo.py`) 전수검사:

| Category | Count |
|---|---|
| CRITICAL (security, secret leak, SQL injection, shell injection) | **0** |
| IMPORTANT (missing type annotation on public function, missing docstring on new helper) | **0** |
| MINOR (in spec 022 scope) | **0** |
| MINOR (pre-existing, out of spec 022 scope) | 3 (cli/content.py:967 `_run_stage(fn)`, cli/content.py:1128 `now_fn()`, storage/content_db.py:1074-1075 no-op except — 모두 spec 015/017/019 era, surgical-change scope 외) |

**0 commit 추가** — surface 가 clean. 운영자 인계 recommend: PASS.

### 3.4.5 Operator zero-base walkthrough (T031 실 GPU + 실 archive 검증) — **새 게이트 PASS**

`reports/spec021-zero-base-walkthrough.md` 의 Phase 1-6 을 운영자
머신 (RTX 3060 Laptop, NixOS) 에서 *실 Takeout archive
`takeouts/takeout-20260511T130817Z-3-001` + 10 mp4 실 영상* 으로
재현 — spec 022 의 6 production-runtime fix (ZB-1 + ZB-2 + F4 + F10
+ F11 + F12) 의 *실측 PASS* 게이트.

| Phase | 결과 (HEAD `cbb57ea`) | spec 022 fix 검증 |
|---|---|---|
| 1 backup | (skipped per operator decision — destructive cleanup 직접 진행) | — |
| 2 `tube-scout doctor` | 16 PASS / 1 WARN / 0 FAIL — heavy-path probe 2 신규 행 PASS (ASR 1.0s, Embed 7.3s) | ZB-1 doctor probe ✓ |
| 3 `admin add-department --department nursing --channel-id UCnh3tm9uQkyA260cAHfl9rg ...` | `✓ 학과 등록 완료: nursing (간호학과) channel_id=UCnh3tm9uQkyA260cAHfl9rg` | F4 production gap 검증 ✓ (web schema adapter 무영향) |
| 4 `collect ingest --department nursing --takeout-dir takeouts/...` | exit 0, `spec-013 v4` stamp 적재. 자막 JSON 10건 + audio_fingerprint 10건. ASR Phase 4 첫 운영 — spec 022 KINETO surface 통과 | ZB-2 v4 stamp ✓ |
| 5 `content embed --department nursing` | exit 0, `Wrote 10/10 embeddings`, ~14s. spec 021 walkthrough `c10::Error` 였던 phase 가 *F11 fix 후 작동* (KINETO env var inject 가 *진짜로* 격리 venv subprocess 까지 전달) | ZB-1 production wrapper ✓ + F11 ✓ |
| 6.1 `reuse analyze --department nursing` | exit 0, run_id `25a1cc8e-…`, tier1 45/45 + tier2 45/45 (19s), 18 high + 27 medium + 0 low confidence, HTML 보고서 적재 `projects/20260523-201112/reuse-department/nursing/index.html` | ZB-2 `reuse_runs`/`reuse_checkpoints` 적재 ✓ + F12 schema unification ✓ |
| 6.2 `reuse status --department nursing` | exit 0, `status='success'`, `pairs=45/0`, spec 021 walkthrough `OperationalError: no such table: reuse_runs` 였던 phase 가 *graceful 표 출력* | ZB-2 graceful UX ✓ |

`comparison_results` 적재 검증:
```
SELECT COUNT(*), COUNT(source_video_id), COUNT(video_a_id),
  COUNT(tier1_cosine_score), COUNT(tier2_evidence_score) FROM comparison_results
→ 45 | 45 | 45 | 45 | 45
```

spec 011 컬럼 (`source_video_id`/`target_video_id`/`i1_hash_match`/
`created_at`/`matching_mode`) + spec 019 컬럼 (`video_a_id`/`video_b_id`/
`tier1_*`/`tier2_*`/`confidence`/`evaluated_at`) **모두 채워짐** — F12
schema unification fix 의 *실측 PASS*. spec 011 의 *분석 enrichment
컬럼* (i2~i8, suspicion_score, grade, reuse_pattern, layer_attribution,
baseline_*) 은 *NULL* — spec 023 wave carry-over (§5).

**결론**: 모든 spec 022 active scope 의 production-runtime fix 가
*실 GPU + 실 archive 환경* 에서 *operator walkthrough 1 회로 PASS*. 단
*재실행 시점* F13 추가 carry-over 발견 — §3.4.6 참조.

### 3.4.6 Operator `reuse analyze --force` 재실행 게이트 (T031 follow-up, F13 closure)

§3.4.5 의 첫 PASS 직후, 운영자가 `uv run tube-scout reuse analyze
--department nursing --force` *재실행* 시 `status='failed'
reason='unknown_exit' run_id=9c444168-…` — **F13 발견**. root cause = §1
B-2 F13 amendment 본문 참조 (옛 spec 011 + 신 spec 019 의 두 UNIQUE 공존).

F13 fix (Phase 7, 4 commit) 후 운영자 재검증:

| Phase | 결과 (HEAD `4e2ea0e`) | F13 검증 |
|---|---|---|
| pre-fix: `sqlite_master` UNIQUE check | `grep -c "UNIQUE(source_video_id" → 1` | 옛 UNIQUE 잔존 확인 ✓ |
| `sqlite3 ... "DELETE FROM reuse_runs WHERE status='running';"` | stuck 'running' row 1 cleanup | — |
| `uv run tube-scout reuse analyze --department nursing --force` | exit 0, status='success', tier1 45/45 + tier2 45/45, 18 high + 27 medium | F13 fix ✓ |
| `SELECT COUNT(*), COUNT(DISTINCT run_id) FROM comparison_results` | `90 \| 2` | multi-run 정합 ✓ (45 × 2 run) |
| post-fix: `sqlite_master` UNIQUE check | `grep -c "UNIQUE(source_video_id" → 0` | 옛 UNIQUE 제거 ✓ |
| `SELECT * FROM _schema_version WHERE spec='spec-022'` | `spec-022 \| v1 \| 2026-05-23T11:36:42.629Z` | stamp 적재 ✓ (PK 충돌 회피) |

**`migrate_to_v6` 의 메타 carry-over**: F13 fix 가 unit + adversary mock test
가 못 잡은 production-blocker 였음을 다시 확인 — *재실행 시점* 의 collision
은 *재현 자체가 단방향 state-dependent* (fresh DB 에선 발현 안 됨). closure
protocol 의 *operator quickstart 게이트 의무화* (§5 carry-over 12) 의
*추가 sub-requirement*: **destructive re-run scenario 도 포함 의무**.

`test_migrate_v6_allows_same_pair_different_runs` 가 본 회귀를 *unit test
layer 에서* 잡도록 backstop — 같은 페어 두 run_id INSERT 가 `COUNT(*) == 2`
assertion.

**결론**: F13 까지 closure — *destructive re-run 포함 operator walkthrough
재현 가능* 게이트 통과. spec 022 Stream A *진짜 완전 closure*.

### 3.5 Adversary (10+ persona failure testing)

`subagent_type=adversary` 가 14 persona / 60 scenario 작성:

```
tests/adversary/test_spec022_*.py (14 files)
- concurrent_venv_recreator              (3 scenarios)
- mid_swap_crasher                       (3)
- corrupt_venv_path                      (2)
- stale_lock_holder                      (4)
- operator_overrides_kineto              (3)
- empty_content_db                       (5)
- v3_stamped_legacy_db                   (4)
- doctor_heavy_path_failures             (5)
- departments_json_mixed_shape           (6)
- operator_retries_under_race            (3)
- wrapper_invocation_failure_modes       (7)
- schema_version_corruption              (4)
- phase5_stub_cliff                      (7)
- repo_mtime_cache_attack                (4)
```

| Surface | Scenarios |
|---|---|
| ZB-1 KINETO inject | 4 |
| ZB-2 schema migration | 17 |
| doctor probe | 5 |
| atomic-venv recreation | 26 |
| F4 adapter | 11 |
| Phase 5 stub compliance | 7 |
| **Total** | **60** |

| Status | Count |
|---|---|
| GREEN | 60 |
| RED (production-blocker) | **0** |
| SKIP-operator | 0 |

**A-category 결함 0건 (in mock-adversary scope)** — adversary matrix
는 unit/mock subprocess 만 검증. **실 GPU operator walkthrough (§3.4.5)
가 F11/F12 의 A-category 결함을 추가 발견** — closure protocol 보강
권유 (§5 carry-over 12).

세부 결과: `reports/spec022-adversary-matrix.md`.

---

## 4. FR-013 Release Timing Decision

본 wave 의 *active scope* 는 Stream A 단독 — Stream B 는 별 wave 이양.
2026-05-23 clarification 결정:

- **Stream A → 0.6.3 PATCH 즉시 release.** 운영자 production-flow
  (zero-base walkthrough) 차단 결함 (ZB-1 / ZB-2) 의 fix 가 본 wave 의
  핵심 deliverable. F4 adapter fix 도 Phase 5 중 추가 발견된 동일
  production-runtime 차단 surface (web dropdown 차단) — 함께 0.6.3 에
  ship.
- **Stream B → 0.7.0 MINOR 별 wave 분리.** FR-006 ~ FR-011 의 noun
  cleanup (DB 컬럼 `channel_id` → `youtube_channel_id`, 환경변수
  `TUBE_SCOUT_CHANNEL_ID_<ALIAS>` → `TUBE_SCOUT_YOUTUBE_CHANNEL_ID_<ALIAS>`,
  `channels.json` legacy registry 정식 제거, `--channel` deprecation
  alias 의 0.7.0 정식 제거) 은 schema / 환경변수 / 외부 자동화 의
  *breaking change* 이라 MINOR 단계 (spec 023 candidate, ETA 미정 —
  운영자 안정화 후 결정).

### Release 후속 작업 (운영자 손)

`v0.6.3` tag 후:
- `docs/migration-channel-to-department.md` 의 0.7.0 자리 보존 — Stream
  B 진행 시 갱신.
- 본 spec 022 의 `cli/admin.py` + `cli/collect.py` legacy
  `.channel_id_env` 잔존 surface (§5 carry-over 1) 가 Stream B 의 첫
  task 가 됨.

---

## 5. spec 023 Carry-over Inventory

본 wave 가 *발견했지만 처리 안 한* 결함 / refactor 후보 = **12 항목**.
모두 spec 023 candidate (또는 후속 wave).

| # | 항목 | 출처 | 권고 처리 |
|---|---|---|---|
| 1 | `cli/admin.py:{570,574,589,596,858,894}` + `cli/collect.py:2543` 가 `.channel_id_env` / `.client_secret_env` / `.api_key_env` 를 read — F4 adapter 가 spec 020 row 에 대해 None 노출 후 *silently broken* | F4 fix audit + auditor 보고 | spec 023 Stream B 의 첫 task — `DepartmentEntry` direct read 로 cutover. agenix env var name 합성 (`f"TUBE_SCOUT_CHANNEL_ID_{alias.upper().replace('-', '_')}"`) 패턴 적용. |
| 2 | `cli/content.py:967` — `_run_stage(fn)` 타입 어노테이션 부재 (spec 015 era) | auditor MINOR | spec 023 style-only sweep |
| 3 | `cli/content.py:1128` — `now_fn()` 반환 타입 부재 (spec 019 era) | auditor MINOR | spec 023 style-only sweep |
| 4 | `storage/content_db.py:1074-1075` — no-op `except Exception: raise` 잔존 (spec 017 era) | auditor MINOR | spec 023 cleanup — `with sqlite3.connect(...)` context 가 이미 rollback 보장 |
| 5 | `isolated_venv.py::ensure_embed_venv(force_resync=False)` — `path.exists()` 가 regular file 일 때 True 반환 → 운영자가 `touch <embed-venv-path>` 실수 시 short-circuit, downstream `<path>/bin/python` 실행 실패 | adversary persona 3 (CorruptVenvPathRecoverer) | spec 023 polish — `is_dir()` boundary 추가 |
| 6 | `web/repo/departments_repo.py::_adapt_row` — single-key 휴리스틱 (`"registered_at" in entry`). 가상의 row 가 *둘 다* 키를 가지면 spec-008 분기로 silently drop | adversary persona 11 (DepartmentsJSONMixedShape) | spec 023 polish — 명시적 shape detection 보강 |
| 7 | Stream B 전체 — FR-006 ~ FR-011 noun cleanup wave | spec 022 spec.md Stream B section | spec 023 — 0.7.0 MINOR |
| 8 | spec 020 carry-over 4 E501 src/ long-line (`admin.py:272`, `registry_legacy_migration.py:78,173`, `registry_writer.py:270`) | spec 022 T030 ruff scope 외 | spec 023 또는 별 style sweep — 본 line 들이 `--display` / Pydantic update 식 의 surface 이라 굳이 fix 의무 없음 |
| **9** | **main `.venv` faster_whisper leak — invariant §5 위반** | F11 fix 진단 후속 — `pyproject.toml:125-131` 의 `[tool.uv].default-groups = ["asr", "dev"]` 가 main venv 에 faster_whisper 강제 install. `worker_pool.py:204/245/435` 가 *main venv 에서* `transcribe_audio` + `_load_model` 호출 가능. F11 fix 후 `cli/collect.py` 의 ASR 흐름은 격리 venv 사용 → dead-leak | spec 023 — `default-groups` 정리 + worker_pool cutover 또는 worker_pool 제거 결정 |
| **10** | **doctor `_check_main_venv_leak` probe 가 `torch` 만 검사 (P3)** | F11 fix 진단 후속 — `faster_whisper` / `sentence_transformers` leak 검출 누락. 운영자가 다음 invariant §5 위반 발생 시 doctor 가 못 잡음 | spec 023 — probe 함수 확장 (3 모듈 모두 검사) |
| **11** | **`comparison_results` 의 spec 011 분석 enrichment 컬럼 NULL — *프로젝트 진짜 가치 deliverable*** | F12 fix 진단 후속 — spec 019 Rust worker 가 raw 4-tier (cosine/fp/evidence/confidence) 만 적재. spec 011 의 `i2_cosine_similarity` 대신 `tier1_cosine_score` 별 컬럼 사용. spec 011 의 *분석 모델* (I-3 change_rate, I-4 new_term, I-5 duration_diff, I-6 longest_contiguous, I-7 distribution, I-8 position_diversity, suspicion_score, grade, reuse_pattern, layer_attribution, baseline subtraction) 가 *현재 schema 에는 정의되어 있지만 값 NULL* — 학과 운영자 facing 가치 (4 패턴 분류 / Layer Defense / 검토 workflow / 종합 등급) 가 *현재 작동 안 함* | **spec 023 wave 의 main deliverable** — Python 후처리 layer (Rust worker raw 4-tier 결과 + caption JSON + audio_fp BLOB → spec 011 컬럼 enrichment). 또는 Rust worker 에 직접 구현. ETA: 0.7.0 MINOR. *프로젝트 본질 의도 정합 wave* (Step 2 of 2-step plan, 본 closure board §11 참조). |
| **12** | **spec 020 closure 의 *Rust worker end-to-end 검증 missing*** | F12 fix 의 메타 carry-over — spec 020 가 `_schema_version` 권위 통합 시 *unit test + mock subprocess + audit* 만 검증, *실 Rust worker INSERT 호출* 검증 missing. spec 022 가 그것 위에 build 했으나 F12 운영자 검증에서 발견. closure protocol 자체의 결함 | spec 023 closure protocol — *모든 schema-touching wave 의 closure 게이트에 operator quickstart 게이트 의무화* (closure board template 갱신) |

---

## 6. Production Handoff Guide (운영자 액션)

본 closure board 가 작성된 시점부터 운영자가 직접 해야 하는 작업:

### 6.1 T031 — quickstart 실 GPU 재실행 (운영자 검증)

```bash
cd /home/kjeong/localgit/tube-scout
git checkout 022-runtime-stability-vocab-cleanup
git log --oneline cffaced  # spec 022 HEAD 확인

# zero-base 시뮬레이션 — spec 021 보고서의 Phase 1-6 재현
./scripts/zero-base-walkthrough.sh --department nursing
# 또는 manually:
#   tube-scout admin add-department --alias nursing --display 간호학과 --channel-id UC... --channel-id-env ... --client-secret-env ... --api-key-env ...
#   tube-scout collect ingest --department nursing --from-takeout <archive>
#   tube-scout content embed --department nursing
#   tube-scout reuse analyze --department nursing
#   tube-scout reuse status
```

**기대 결과**: 모든 phase exit 0 + 마지막 `reuse status` 가 ≥1 run 표시
+ raw Python traceback 노출 0. doctor heavy-path probe 의 ASR + Embed
venv 행이 PASS + GPU 사용 가능 시 GPU 행 PASS (RTX 3060 Laptop 또는
RTX 4070 Ti).

**fail 시**: spec.md FR-001 ~ FR-005 reference 로 결함 재현 가능 surface
명시 후 issue 작성.

### 6.2 Master fast-forward + tag v0.6.3

```bash
cd /home/kjeong/localgit/tube-scout
git checkout master
git pull --ff-only
git merge --ff-only 022-runtime-stability-vocab-cleanup
git tag -a v0.6.3 -m "spec 022 Stream A — production-runtime 안정화 (ZB-1 + ZB-2 + atomic venv + doctor heavy-path + F4 adapter + 48 RED carry-over GREEN)"
git push origin master
git push origin v0.6.3
```

### 6.3 후속 — Stream B 진입 결정

본 closure board §5 carry-over 1 (`cli/admin.py` stale call sites) 가
Stream B 의 첫 task — 운영자가 production stability 안정 (1-2주 운영
관찰) 후 spec 023 시드 (`idea/idea-spec023-stream-b-noun-cleanup.md`
권장 파일명) 작성 + speckit 진입.

---

## 11. 장기 지속성 결정 — *프로젝트 본질 의도 정합 2-step plan*

spec 022 closure 의 *F12 진단* 이 *더 깊은 carry-over* 노출 — spec 019
worker 가 spec 011 의 분석 모델을 **raw 4-tier 만 채움**, *프로젝트의
본질 가치 deliverable* (학과 운영자 facing 의 *4-pattern + Layer Defense
+ 종합 등급 + 검토 workflow*) 가 *현재 schema 에 정의되어 있지만 NULL*.

2026-05-23 사용자 결정: **2-step plan** — *장기 지속 가능 + 프로젝트
지향 정합* 위한 wave 분리.

### Step 1 (본 closure board, 0.6.3 PATCH ship)

- spec 022 active scope: ZB-1 (KINETO env inject) + ZB-2 (schema
  migration + graceful UX) + F4 (web schema adapter) + F10 (test_step
  argv drift) + F11 (invoke_wrapper uv-run drop) + **F12 (Rust SQL
  schema unification minimal patch — B-3 amendment)**.
- reuse analyze 의 *exit 0 + 보고서 4-tier surface* 작동. spec 011
  분석 enrichment 컬럼은 NULL (§5 carry-over 11).
- spec 022 의 *원래 scope (production-runtime 안정화)* 보존 — wave
  의미 희석 0.

### Step 2 (spec 023 wave, 0.7.0 MINOR — 별 wave, ETA 1-2주)

- **spec 011 분석 모델 완전 구현** = 프로젝트의 *진짜 가치 deliverable*
  복원. Python 후처리 layer (Rust worker raw 4-tier + caption JSON +
  audio_fp BLOB → spec 011 의 *I-2~I-8 정량 + Layer A/B/C/D defense
  + 4-pattern 분류 + suspicion_score + grade + 교수 baseline 빼기*).
- spec 022 §5 carry-over 9~12 (main venv leak / doctor probe gap /
  spec 011 분석 enrichment / closure protocol 보강) 도 동일 wave.
- 운영자 *full UX* 적재 — 학과 운영자가 *실제로 사용하는 가치*
  복원.

### 권위 의도 정합 평가

| 평가 축 | Step 1 (현재) | Step 2 (spec 023) |
|---|---|---|
| spec 022 의 scope | production-runtime 안정화 ✓ | (spec 023 의 scope — 분석 모델 완전 구현) |
| 학과 운영자 가치 | *부분 surface* (4-tier raw) — 일단 reuse 흐름 작동 | *완전 surface* (4-pattern + Layer Defense + 종합 등급) |
| 권위 spec 명확성 | spec 022 = runtime closure / spec 023 = analysis closure (역할 분리 명확) | 동일 |
| 장기 기술 부채 | spec 011 enrichment 컬럼 NULL — *명시된 carry-over*, 기술 부채 가시화 | 부채 closure |
| 운영자 신뢰성 | *0.6.3 PATCH = runtime 안정화* — 명시된 의미 정합 | *0.7.0 MINOR = analysis 완전 구현* — 새 가치 release |

본 plan 이 *겉보기 fix* 가 아닌 *근본 지향 정합* 임을 운영자에게 명시.

---

## 7. Closure 판정

| 게이트 | 결과 |
|---|---|
| FR 추적률 6/6 (FR-001 ~ FR-005 + SC-001/SC-002) | PASS — `reports/spec022-phase3-4-review.md` |
| 48 RED carry-over 전환 | PASS — 48/48 GREEN (T022 분류 + T024 9 commit) |
| F4 escalation closure | PASS — 1 src commit, regression test 2건, xfail removed |
| Cross-Spec Boundaries B-1~B-8 보존 | 8/8 PASS (§1) — **B-2 F13 amendment 포함** |
| pytest matrix Δ (신규 RED 0) | PASS — base 49 → HEAD 0 (§3.1) |
| Ruff (spec 022 신규 0) | PASS (§3.2) |
| Shell regression | PASS — 6/6 (§3.3) |
| Auditor (0 CRITICAL / 0 IMPORTANT / 0 MINOR in scope) | PASS (§3.4) |
| Adversary (60/60 GREEN, 0 production-blocker) | PASS (§3.5) |
| Operator zero-base walkthrough (실 GPU + 실 archive) | PASS — Phase 1-6 (§3.4.5) |
| **Operator `reuse analyze --force` 재실행 게이트 (F13)** | **PASS — Phase 7 (§3.4.6), `comparison_results` multi-run 정합 ✓, `.v5.bak` byte-identical ✓** |
| v6 migration unit tests | PASS — 8/8 GREEN (`test_v6_migration.py`) |

**Final**: **CLOSURE BOARD ALL PASS — F13 까지 진짜 완전 closure** — spec
022 Stream A 는 0.6.3 PATCH release ready. 운영자 master fast-forward
+ tag v0.6.3 진입 가능.

---

## 8. 참조

- spec: `specs/022-runtime-stability-vocab-cleanup/spec.md`
- tasks: `specs/022-runtime-stability-vocab-cleanup/tasks.md`
- plan: `specs/022-runtime-stability-vocab-cleanup/plan.md`
- contracts: `specs/022-runtime-stability-vocab-cleanup/contracts/{embed-wrapper-env-injection,reuse-status-graceful,doctor-heavy-path-probe}.md`
- Phase 3+4 review: `reports/spec022-phase3-4-review.md`
- Phase 5 hand-off: `reports/spec022-handoff-20260523.md`
- Phase 5 분류: `reports/spec022-carry-over-classification.md`
- Adversary matrix: `reports/spec022-adversary-matrix.md`
- Zero-base baseline: `reports/spec021-zero-base-walkthrough.md`
- 본 closure board: `reports/spec022-closure-board.md`
- Commits: `fbbdbcb..4e2ea0e` (36 commit + 본 closure board F13 update self-commit = 37, F13 schema migration v6 + Phase 7 4 commit 포함)
- F13 hand-off (재session 패턴 보존, F13 closure 후 archival): `reports/spec022-handoff-20260523-v2.md`
