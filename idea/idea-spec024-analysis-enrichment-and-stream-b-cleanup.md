# spec 024 — Reuse 분석 모델 enrichment + Stream B 어휘 cleanup + Closure protocol 보강

**Date**: 2026-05-23 (initial draft) / **이관**: 2026-05-23 (운영자 결정)

## Reassignment 사유

이 시드는 **원래 spec 023 으로 작성**됐으나, 운영자가 `reuse analyze`
산출 결과를 직접 검증 (`xdg-open
projects/20260523-215950/reuse-department/nursing/index.html` 시점) 후
**비교 분석 알고리즘 자체의 결함** (fp_align_score 분모 정의 +
blend `(None, Some)` single-signal path + e5 cluster collapse + span
없이 high 분류 + 보고서 추적성 부재) 발견. 본 시드의 *enrichment scope*
는 *raw 4-tier 알고리즘 자체가 신뢰 가능해진 후* 의무인 *후속 layer* —
*prerequisite* 인 알고리즘 fix wave 가 시급. 따라서 본 시드를
**spec 024 로 이관**하고 **spec 023 = 비교 알고리즘 + confidence +
보고서 추적성 fix** (긴급 wave) 로 재배치.

**참고**: `idea/idea-spec023-reuse-algorithm-trust-and-traceability.md`
(신규 spec 023 시드, 본 시드의 prerequisite).

## Reference memory (시드 작성 시 참고한 권위 surface)

본 시드는 다음 권위 문서/데이터 surface 를 종합해 작성됐다. 향후
`/speckit.specify` 단계 진입 시 *동일 reference* 를 그대로 입력으로
사용 가능하도록 명시 보존:

- **closure board**: `reports/spec022-closure-board.md` §1 (B-1~B-8
  boundaries), §3.4.5/§3.4.6 (운영자 zero-base + destructive re-run
  게이트), §5 (carry-over inventory 12 항목), §11 (2-step plan).
- **CLAUDE.md 0.6.3 entry** (line 81): F11/F12/F13 carry-over 진단 +
  *Out of Scope* 명시 = spec 023/024 wave 후보 항목들.
- **spec 011 권위 문서**: `specs/011-reuse-fullstack-subtitle/{spec.md,
  data-model.md,plan.md,research.md}` — *분석 모델 정의* (5+3 정량
  지표 / 4-pattern 분류 / Layer A-D defense / suspicion_score / grade /
  교수 baseline 빼기 / professor_pool / baseline_corpus / phrase_whitelist).
- **spec 019 권위 문서**: `specs/019-reuse-rust-worker/{spec.md,
  contracts/sqlite-schema.md,data-model.md}` — Rust worker raw 4-tier
  적재 path + v5 migration.
- **spec 020 권위 문서**: `specs/020-cross-spec-integration-closure/{spec.md,
  research.md,data-model.md}` — `_schema_version` 단일 권위 +
  unified registry (`departments.json`).
- **spec 021 권위 문서**: `specs/021-cli-vocabulary-consistency/{spec.md,
  quickstart.md,contracts/}` — Stream B 부분 closure + `--channel`
  deprecation alias 한 release 약속.
- **spec 022 권위 문서**: `specs/022-runtime-stability-vocab-cleanup/{spec.md,
  contracts/,quickstart.md,tasks.md,plan.md}` — Stream A 종결 + F10/
  F11/F12/F13 운영자 carry-over.
- **운영자 zero-base 보고서**: `reports/spec021-zero-base-walkthrough.md`
  — Phase 1-6 실 GPU walkthrough (ZB-1/ZB-2 발견 출처).
- **F13 hand-off 보고서**: `reports/spec022-handoff-20260523-v2.md` —
  F13 schema migration v6 의 fix plan + spec name 결정 (`spec-022 v1`
  vs `spec-019 v6` PK 충돌 분석).
- **알고리즘 결함 진단 결과** (운영자 nursing 10 영상 데이터셋 검증
  시점, 2026-05-23): `sUJbkkYzNGc` 영상 (duration 105s, fp_bytes 1871)
  이 *7 페어에서 evidence ≥ 0.985* outlier — fp_align_score 의
  *max_len 분모* + *short fingerprint 의 sliding hamming 상한 inflation*
  결함. e5-large cosine 분포 0.818~1.000 (mean 0.861) cluster collapse.
  span_info_json = `[]` 인 페어가 confidence='high' 산출 — spec 011
  의도 위배 의심. 본 진단은 신규 spec 023 wave 의 1차 권위.

**※ 본 시드 작성 시점 이후 spec 023 wave 가 raw 알고리즘 fix 를
종결하면, 본 spec 024 시드의 Stream X scope 의 *입력 신호* (Rust
worker 산출 4-tier + caption JSON + audio_fp BLOB) 가 *신뢰 가능한 값*
이 됨. 그 시점부터 본 enrichment layer 가 의미.**

---

**Source (origin)**: spec 022 (Production-runtime 안정화 + Stream A) 0.6.3
master 머지 직후의 closure board (`reports/spec022-closure-board.md`
§5 carry-over inventory 12 항목 + §11 *2-step plan* + F13 메타 carry-over)
+ spec 022 운영자 검증 시점에 발견된 *알고리즘 결함* (별도 spec 023 wave
로 처리).
**Predecessor specs (갱신)**: 011 (Content Reuse Detection — 분석 모델
정의), 019 (Reuse Rust Worker — raw 4-tier 적재), 020 (Cross-Spec
Integration Closure — `_schema_version` 단일 권위), 021 (CLI 어휘 일관성
— Stream B 부분 closure), 022 (Production-runtime 안정화 — Stream A +
F10~F13 운영자 carry-over), **023 (Reuse 비교 알고리즘 + confidence +
추적성 fix — *본 spec 024 의 prerequisite*)**.
**Target release (Stream X — main deliverable)**: 0.7.0 MINOR — spec 011
의 *분석 enrichment 컬럼* (i2~i8, suspicion_score, grade, reuse_pattern,
layer_attribution, baseline_*) 을 *실제로 채우는* Python 후처리 layer
추가. 학과 운영자 facing 의 *진짜 가치 deliverable* (4-pattern 분류 +
Layer A/B/C/D defense + 종합 등급 + 검토 workflow) 복원.
**Target release (Stream Y — vocab cleanup, breaking changes)**: 0.7.0
MINOR 동반 또는 0.7.1 PATCH — DB 컬럼 / 환경변수 / legacy registry rename
+ `--channel` deprecation alias 정식 제거 (spec 022 Stream B 미완 wave).
**Target release (Stream Z — closure protocol 보강, 메타)**: 0.7.0 MINOR
번들 — *모든 schema-touching wave* 의 closure 게이트에 operator
quickstart 게이트 + destructive re-run scenario 의무화. closure board
template + AGENTS.md / CLAUDE.md 의 closure-protocol section 갱신.
**진행 분기 권장**: Stream X 는 *분석 layer* / Stream Y 는 *vocab
breaking* / Stream Z 는 *process 메타* — surface + 운영자 충격 +
검증 게이트가 달라 *최소 2 spec* (X + (Y/Z 묶음)) 분리 진행 권장.
본 시드 안에서 세 갈래 모두 명시하되 `/speckit.specify` 단계에서
분리 결정.

---

## Background

spec 022 Stream A 종결 (0.6.3 PATCH ship, 2026-05-23) 시점에 두 가지
*근본 진실* 이 가시화됐다.

**진실 1 — spec 011 분석 모델이 *현재 schema 정의되어 있지만 NULL***.
spec 019 Rust worker 가 raw 4-tier (cosine / fp_hamming / evidence_score /
confidence) 만 적재 → `comparison_results` 의 spec 011 enrichment 컬럼
(`i2_cosine_similarity`, `i3_change_rate`, `i4_new_term_count`,
`i5_duration_diff_seconds`, `i6_longest_contiguous_seconds`,
`i7_distribution_dispersion`, `i8_position_diversity`, `suspicion_score`,
`grade`, `reuse_pattern`, `layer_attribution`,
`baseline_subtracted_length_seconds`, `pre_subtraction_i2`,
`pre_subtraction_i6`) 가 *모두 NULL*. 운영자가 *실제로 보는* 가치 —
4-pattern 분류 / Layer A/B/C/D defense / suspicion_score / 종합 등급 /
검토 workflow / 교수 baseline 빼기 — 가 *현재 작동 안 함*. spec 022
closure board §11 *2-step plan* 의 *Step 2 = spec 023 wave* 권유.

**진실 2 — closure protocol 자체가 *mock-layer 만 검증* 한계 노출**.
spec 022 closure 직후 운영자 실 GPU + 실 Takeout archive walkthrough
에서 **A-category production-blocker 4건** (F10/F11/F12/F13) 추가 발견.
모두 unit + adversary mock test 가 cover 못 한 surface. 특히 F13 은
*destructive re-run* 시점에만 발현되는 state-dependent 결함 — closure
protocol 의 *operator quickstart 게이트 의무화* + *destructive re-run
scenario 포함* sub-requirement 도입 필요.

**진실 3 — Stream B (FR-006~FR-011) breaking change 가 아직 미완료**.
spec 021 closure 시점 (0.6.2) 에서 `--channel <alias>` → `--department
<alias>` rename + 한 release deprecation alias 약속. 0.7.0 시점 정식
제거 의무. 그 외 DB 컬럼 `channel_id` → `youtube_channel_id` /
환경변수 `TUBE_SCOUT_CHANNEL_ID_<ALIAS>` rename / `channels.json`
legacy registry 정식 제거 모두 *0.7.0 MINOR breaking* 으로 묶임.
spec 022 §5 carry-over #1 의 `cli/admin.py:{570,574,589,596,858,894}`
+ `cli/collect.py:2543` 의 `.channel_id_env` legacy access 가
Stream B 의 *첫 task* 로 명시.

---

## Problem

### Stream X — spec 011 분석 모델 NULL 적재 결손 (main deliverable)

spec 011 `data-model.md` 가 정의한 *5 정량 지표* (I-1 ~ I-5) + spec 011 v2
가 추가한 *3 정량 지표* (I-6 ~ I-8) + *4-pattern 분류 모델* (`reuse_pattern`)
+ *4-layer defense* (`layer_attribution`: Layer A 공통 어휘 / Layer B 교수
baseline / Layer C 강의 메타데이터 / Layer D 신호 등급) + *suspicion_score*
종합 점수 + *grade* (P0/P1/P2/P3 우선순위) + *교수 baseline 빼기*
(`baseline_subtracted_length_seconds`, `pre_subtraction_i2`,
`pre_subtraction_i6`) 가 *현재 schema 컬럼으로 존재* + *NULL 적재* 상태.

운영자가 `reuse analyze --department nursing` 실행 → exit 0 + HTML 보고서
적재 → 보고서 안 *4-tier raw* 만 노출 (`tier1_cosine_score`,
`tier1_fp_hamming`, `tier2_evidence_score`, `confidence`). spec 011
권위 surface 의 4-pattern (`completely_reused` / `partial_reused` /
`structural_reused` / `unrelated`) + Layer defense + 등급 + 교수
baseline 빼기 *완전 부재* → 학과 운영자의 검토 workflow 시작점 부재.

#### Stream X 처리 방향 (clarification 필요)

| 결정 축 | Option A | Option B |
|---|---|---|
| enrichment layer 위치 | **Python 후처리** — Rust worker raw 4-tier 결과 + caption JSON + audio_fp BLOB 을 입력으로 spec 011 컬럼 enrichment 계산 | **Rust worker 직접** — Rust worker 안에 spec 011 enrichment 알고리즘 통합 |
| 권위 trade-off | Python = 빠른 iteration + spec 022 B-3 boundary (Rust worker 무변경) 유지 + 분석 모델 변경 시 Rust 빌드 불필요 | Rust = 단일 권위 + 성능 이점 + caption / audio_fp 입력 path 단순 |
| 추천 | **Option A 권장** — *분석 모델 자체가 iteration-heavy* (4-pattern 정의 + Layer defense 가중치 + baseline 빼기 threshold 등 운영자 협의 surface 다수). Python 후처리는 *Rust 산출 위에 layer* 라 spec 022 closure 약속 유지 + breaking change 0. | 후속 wave 에서 안정화되면 마이그레이션 가능 |

#### Stream X 의 enrichment 입력 path

- *spec 019 Rust worker 산출*: `comparison_results.{tier1_cosine_score,
  tier1_fp_hamming, tier2_evidence_score, confidence, span_info_json,
  evaluated_at, run_id}` (이미 적재)
- *spec 011 era 입력*: `02_analyze/captions/<video_id>.json` (caption
  JSON, 자막 segment + timestamp), `audio_fingerprint.fingerprint` BLOB
  (chromaprint, 음향 지문)
- *spec 011 era state*: `professor_pool` / `professor_pool_membership`
  (교수 ID + 채널 / author marker) / `baseline_corpus` (교수별 baseline
  phrase) / `phrase_whitelist` (교수별 화이트리스트) — spec 011 v2
  migration 에서 *테이블 생성됐으나 채우는 워크플로우 부재*

#### Stream X 결정 surface (clarification round 의무)

1. **4-pattern 분류 threshold**: 정확한 i2/i6 임계값 (예: `i2 ≥ 0.85 AND
   i6 ≥ 30s → completely_reused`) — spec 011 권위 문서가 정의했나, 운영자
   협의 필요한가?
2. **Layer A 공통 어휘** (학과 도메인 일반 phrase) baseline 입력 path —
   학과 별로 별도? 전 학과 공유?
3. **Layer B 교수 baseline** — `baseline_corpus` 테이블이 *seed 부재*.
   교수별 *과거 영상에서 자동 추출* (예: 모든 영상에 ≥80% 등장하는 phrase)
   vs *수동 등록* — 운영자 결정.
4. **Layer C 강의 메타데이터** — `video_metadata.title` / `category` /
   업로드 시점 — 어떤 신호를 weight 로 사용?
5. **Layer D 신호 등급** — 4-tier raw + Layer A/B/C 결과를 종합한 등급
   공식. spec 011 권위가 있나 새 정의가?
6. **`suspicion_score` 계산 공식** — i1~i8 가중합 + Layer 결과 — 정확
   공식.
7. **`grade` 매핑** — `suspicion_score` 분위 + Layer attribution → P0~P3
   매핑 규칙.
8. **교수 baseline 빼기 계산** — `pre_subtraction_i2` / `pre_subtraction_i6`
   이 *baseline 빼기 *전* 값* 인지 *후* 값* 인지 spec 011 권위 확정 필요.

### Stream Y — Stream B vocab cleanup wave (breaking changes)

| FR | 작업 | 영향 surface |
|---|---|---|
| FR-006 | DB 컬럼 `channel_metadata.channel_id` → `youtube_channel_id` rename + ALTER migration | SQLite v7 마이그레이션 |
| FR-007 | 환경변수 `TUBE_SCOUT_CHANNEL_ID_<ALIAS>` → `TUBE_SCOUT_YOUTUBE_CHANNEL_ID_<ALIAS>` rename + 한 release 동안 fallback | 운영자 `.envrc` + agenix secret |
| FR-008 | `channels.json` legacy registry 정식 제거 — spec 020 unified `departments.json` 단일 권위 cutover | `registry_legacy_migration.py` 제거 또는 detection-only mode |
| FR-009 | `--channel` deprecation alias 의 0.7.0 정식 제거 — spec 021 closure 의 한 release 약속 만기 | `cli/*.py` 의 `Option(..., hidden=True, deprecated=True)` 패턴 제거 |
| FR-010 | `cli/admin.py:{570,574,589,596,858,894}` + `cli/collect.py:2543` 의 `.channel_id_env` / `.client_secret_env` / `.api_key_env` legacy access → `DepartmentEntry` direct read cutover (spec 022 §5 carry-over #1) | runtime 호환성 |
| FR-011 | 후속 surface — docs/migration / CI gate / external automation 점검 | docs only |

#### Stream Y 가 *Stream X 와 묶일지* vs *분리될지*

- **묶기 권장 case**: 0.7.0 MINOR 한 wave 에 *분석 모델 완성 + vocab
  breaking* 동시. 한 release 동안 운영자에 *한 번* breaking 충격.
- **분리 권장 case**: Stream X 가 *iteration-heavy + clarification 다수*
  → Stream Y 의 vocab rename 이 진행 차단. Stream Y 만 별 wave (0.7.1 또는
  0.7.0 동반 sub-wave) 로 빠른 ship + Stream X 는 *충분한 clarification
  round* 후 진행.
- **결정 의무**: `/speckit.specify` 단계에서 결정. 본 시드는 *두 wave 분리
  권장* — main deliverable (Stream X) 가 *운영자 협의 surface* 가 압도적이라
  vocab rename 의 빠른 ship 을 막을 이유 없음.

### Stream Z — Closure protocol 보강 (메타 carry-over)

spec 022 §5 carry-over #12 + F13 sub-requirement. *모든 schema-touching
wave* 의 closure 게이트에 다음 의무 추가:

1. **Operator quickstart 게이트 의무화** — closure board 의 `Final` 판정
   row 에 *"Operator zero-base walkthrough (실 GPU + 실 archive) PASS"*
   row 추가. spec 022 §3.4.5 처럼 *실측 phase 별 결과 표* 적재.
2. **Destructive re-run scenario 포함** — F13 같이 *재실행 시점* 의
   state-dependent 결함 차단 위해 closure 게이트가 *`--force` / `--rebuild`
   / `--reset` 류 destructive 명령의 *두 번째* 실행* 도 PASS 의무.
3. **State-dependent test backstop** — `test_migrate_v6_allows_same_pair_different_runs`
   처럼 *production state transition* 을 unit layer 에서 잡는 test 패턴을
   AGENTS.md / CLAUDE.md 의 closure protocol section 에 *recipe* 로 적재.

#### Stream Z 의 처리 surface

- `reports/spec*-closure-board.md` template 갱신 — Final 판정 row 의 2개
  신규 게이트 (operator quickstart + destructive re-run).
- `AGENTS.md` / `CLAUDE.md` 의 closure-protocol section 갱신.
- speckit `/speckit.checklist` 의 task template 에 *operator destructive
  re-run* checklist item 추가.

### 추가 carry-over (Stream X/Y/Z 중 하나에 흡수)

| # | 항목 | 출처 | 권고 stream |
|---|---|---|---|
| 5 | `isolated_venv.py::ensure_embed_venv(force_resync=False)` — `path.exists()` 가 regular file True 반환 → `is_dir()` boundary 추가 | spec 022 §5 #5 (adversary persona 3) | Stream Y polish |
| 6 | `web/repo/departments_repo.py::_adapt_row` — single-key 휴리스틱, 둘 다 키 보유 시 spec-008 분기로 silently drop | spec 022 §5 #6 (adversary persona 11) | Stream Y polish |
| 9 | `pyproject.toml:125-131` `[tool.uv].default-groups = ["asr", "dev"]` 가 main `.venv` 에 faster_whisper leak — invariant §5 위반 (F11 fix 후 dead-leak) + `worker_pool.py:204/245/435` 동반 cutover | spec 022 §5 #9 | Stream Y critical |
| 10 | `doctor::_check_main_venv_leak` probe 가 `torch` 만 검사 — `faster_whisper` / `sentence_transformers` 누락 | spec 022 §5 #10 | Stream Y critical (probe 확장) |
| 2-4, 8 | `cli/content.py:967` `_run_stage(fn)` 타입 / `cli/content.py:1128` `now_fn()` return 타입 / `storage/content_db.py:1074-1075` no-op except / `admin.py:272` 등 4 E501 long-line | spec 022 §5 #2-4, #8 | 별 style sweep wave 또는 Stream Y polish |

---

## Goals

### Stream X (P0 main)

1. **운영자 facing 의 *진짜 가치* 복원** — `reuse analyze` 후 HTML 보고서가
   *4-pattern 분류 + Layer A/B/C/D defense + suspicion_score + grade +
   교수 baseline 빼기* 까지 노출. 학과 운영자가 *검토 workflow 진입 가능*.
2. **spec 011 권위 surface 정합** — `comparison_results` 의 spec 011
   enrichment 컬럼 *모두 채워짐*. NULL 0건.
3. **iteration capacity 확보** — Python 후처리 layer 라 분석 모델 변경
   surface 가 *Rust 빌드 불필요*. 운영자 협의 후 fast iteration.

### Stream Y (P1 vocab)

1. **0.7.0 breaking 한 번에** — DB 컬럼 / 환경변수 / legacy registry /
   deprecation alias 모두 정식 제거. 운영자 충격 1회.
2. **spec 020 unified registry 단일 권위 cutover 완료** — `channels.json`
   legacy 완전 제거 + `DepartmentEntry` direct read 권위.
3. **invariant §5 dead-leak closure** — `default-groups` 정리 + worker_pool
   cutover + doctor probe 확장.

### Stream Z (P0 메타)

1. **closure protocol 의 *production-blocker 차단 게이트 보강*** — F10~F13
   같은 *unit/mock 못 잡는* state-dependent 결함을 *closure 시점에 차단*.
2. **template 의무화** — 본 spec 023 closure 부터 신규 게이트 적재 + 후속
   wave 마다 의무.

---

## Non-Goals

- spec 011 의 *5 정량 지표 정의 자체* 변경 — 권위 spec 011 의 정의 보존.
  변경 필요 시 별 wave + Constitution amendment.
- spec 019 Rust worker 의 raw 4-tier 알고리즘 변경 — Stream X 는 *후처리
  layer* 라 worker 무변경 (B-3 boundary 유지).
- 학과 간 비교 추가 — spec 019 가 *학과 단위 nC2* 권위. cross-department
  비교는 별 wave 후보 (영구 보류 가능).
- ANN (Approximate Nearest Neighbor) 도입 — spec 019 의 *전수 nC2*
  권위 유지. n×n+신규 incremental pattern 만.

---

## Acceptance signals

### Stream X

- `comparison_results` 의 spec 011 enrichment 컬럼 NULL 비율 → 0%
  (모든 *적격 페어* 가 i2~i8 + suspicion_score + grade + reuse_pattern +
  layer_attribution + baseline_* 모두 채워짐).
- `reuse analyze --department <alias>` 후 HTML 보고서 안 *4-pattern 분포*
  + *Layer A/B/C/D defense 분포* + *grade 분포* + *suspicion_score
  히스토그램* 표시.
- 운영자 zero-base walkthrough 의 *Phase 6.3 (신규)* — *검토 workflow
  진입 (P0 페어 1개 선택 → web UI 검토 표시)* PASS.
- unit + integration test coverage: Layer A/B/C/D defense 의 *6 boundary
  case* (공통 어휘 / 교수 baseline / 메타데이터 / 신호 등급 / 빼기 후
  threshold 통과 / 빼기 후 threshold 탈락) 모두 GREEN.

### Stream Y

- `git grep "channel_id"` 결과 → spec 020 unified registry 권위 surface
  외 0건 (또는 정당화 된 `youtube_channel_id` 만).
- `tube-scout admin add-department --channel <alias>` → typer error
  (alias 정식 제거 확인).
- `pyproject.toml`: `[tool.uv].default-groups` → `["dev"]` 만 (asr 제거).
- `doctor::_check_main_venv_leak` → `torch` + `faster_whisper` +
  `sentence_transformers` 3 module 모두 검사 + PASS.
- spec 020 `_schema_version` 권위 + spec 023 의 v7 stamp 적재.
- 운영자 .envrc / agenix migration guide 동반 적재.

### Stream Z

- `reports/spec023-closure-board.md` 의 Final 판정 table 에 *Operator
  quickstart gate PASS* + *Destructive re-run gate PASS* 2 row 적재.
- AGENTS.md / CLAUDE.md 의 closure-protocol section 에 *operator
  destructive re-run* 의무 명시.
- speckit `/speckit.checklist` template 에 *destructive re-run scenario*
  checklist item 적재.

---

## Out-of-Scope (본 wave 외 — 후속 또는 영구 보류)

- spec 011 의 *5 정량 지표 정의 자체* 변경 (Constitution amendment 의무).
- spec 019 Rust worker 의 raw 4-tier 알고리즘 변경 (B-3 boundary).
- 학과 간 비교 (cross-department reuse detection) — 별 wave 후보, 영구
  보류 가능.
- ANN 도입 — spec 019 권위.
- spec 022 §5 carry-over #2/#3/#4/#8 style sweep — 별 wave 후보
  (또는 Stream Y 흡수).
- 0.7.0 후 운영자 1-2 주 운영 안정화 관찰 — 진행 차단 surface 가 발견
  되면 0.7.1 PATCH 후속.

---

## Related artifacts

- spec 011: `specs/011-reuse-fullstack-subtitle/{spec.md,data-model.md,
  plan.md}` — *분석 모델 권위*
- spec 019: `specs/019-reuse-rust-worker/{spec.md,contracts/sqlite-schema.md,
  data-model.md}` — Rust worker + v5 migration
- spec 020: `specs/020-cross-spec-integration-closure/{spec.md,research.md,
  data-model.md}` — `_schema_version` 단일 권위
- spec 021: `specs/021-cli-vocabulary-consistency/{spec.md,quickstart.md,
  contracts/}` — Stream B 부분 closure
- spec 022: `specs/022-runtime-stability-vocab-cleanup/{spec.md,
  contracts/,quickstart.md}` + `reports/spec022-closure-board.md` —
  Stream A 종결 + carry-over inventory
- 운영자 zero-base: `reports/spec021-zero-base-walkthrough.md`
- spec 022 운영자 carry-over: `reports/spec022-closure-board.md`
  §3.4.5 + §3.4.6 + §5 + §11

---

### Stream W — 영상별 전수 데이터 export 표 (★ 운영자 추가 요청 2026-05-24)

**Source**: spec 023 closure 후 운영자 검토 시점에 발견된 *데이터 제공 surface 누락*.
spec 023 의 보고서가 *의심쌍 표 + 페어별 상세 페이지* 만 제공하고, *영상별로 추출된 모든 데이터를 일괄 표로 export 하는 surface 부재*.

#### 운영자 facing 가치

교무과 / 관리자가 *재사용 분석 결과* 외에도 *다른 분석을 위한 인사이트 발굴* 을 원할 때, 다음을 *spreadsheet 1개 또는 SQLite view 1개* 로 받아 *외부 도구* (Excel, R, pandas, Tableau 등) 에서 자체 분석 가능해야 함:

#### 산출물 — 영상별 전수 데이터 표 (column 후보)

##### A. 영상 identity + metadata (운영자 facing 식별 정보)

| Column | 의미 | 출처 |
|---|---|---|
| `video_id` | YouTube 영상 ID | `video_metadata` |
| `video_title` | 영상 제목 | `video_metadata` |
| `professor_name` | 교수자명 | `video_metadata` 또는 `parsed_titles` |
| `course_name` | 과목명 | `parsed_titles` |
| `academic_year` | 학년도 (예: 2026) | `parsed_titles` |
| `semester` | 학기 (1/2) | `parsed_titles` |
| `week_number` | 주차 | `parsed_titles` |
| `session_number` | 차시 | `parsed_titles` |
| `duration_seconds` | 영상 길이 | `video_metadata` |
| `uploaded_at` | 업로드 일시 | `video_metadata` |

##### B. 추출 데이터의 메타 정보 (저장 위치 + 식별자 + 용량 + 추출일)

| Column | 의미 | 비고 |
|---|---|---|
| `caption_storage_path` | 자막 JSON 파일 절대 경로 | `data/<dept>/02_analyze/transcripts/<video_id>.json` |
| `caption_file_size_bytes` | 자막 파일 용량 | OS stat |
| `caption_extracted_at` | 자막 추출 일시 | JSON 안 timestamp 또는 file mtime |
| `caption_source` | 자막 추출 방식 (ASR / YouTube 원본 / 수동) | `processing_status.caption_source_detail` |
| `caption_segment_count` | 자막 segment 수 | JSON parse |
| `caption_total_chars` | 자막 총 글자 수 | JSON aggregate |
| `fingerprint_db_id` | 음향 지문 DB row 식별자 | `audio_fingerprint.video_id` (PK 자체) |
| `fingerprint_byte_length` | 음향 지문 바이트 수 | `audio_fingerprint.fingerprint_blob` BLOB length |
| `fingerprint_extracted_at` | 음향 지문 추출 일시 | `audio_fingerprint.extracted_at` |
| `embedding_parquet_path` | 임베딩 Parquet 파일 경로 | `data/<dept>/02_analyze/reuse/embeddings.parquet` |
| `embedding_chunk_count` | 본 영상의 chunk 수 (spec 023 chunked schema) | Parquet WHERE `video_id = X` row 수 |
| `embedding_vector_dim` | 벡터 차원 (1024 — e5-large) | Parquet schema |
| `embedding_computed_at` | 임베딩 계산 일시 | Parquet `computed_at` |

##### C. 중간 산물 데이터 (메트릭 계산 과정에서 산출)

| Column | 의미 |
|---|---|
| `cosine_distribution_p25` | 본 영상이 *다른 모든 영상* 과 비교될 때 cosine 분포의 P25 |
| `cosine_distribution_p50` | 동일 P50 |
| `cosine_distribution_p95` | 동일 P95 |
| `cosine_distribution_max` | 본 영상의 *최고 cosine 페어 상대 영상 ID* + 그 cosine 값 |
| `fp_hamming_distribution_p25` | 음향 지문 hamming 분포 P25 |
| `fp_hamming_distribution_p95` | 동일 P95 |
| `total_pairs_evaluated` | 본 영상이 분석에 사용된 페어 수 (N-1 개 다른 영상과 페어링) |
| `pairs_passed_tier1` | tier1 통과 페어 수 |
| `pairs_classified_high` | high 분류 페어 수 |
| `pairs_classified_medium` | medium 분류 페어 수 |
| `pairs_classified_low` | low 분류 페어 수 |
| `is_skipped_short_duration` | 0/1 — 짧은 영상 filter 로 skip 됐는지 |

##### D. 페어 단위 reuse 결정 메트릭 (페어별 row — 위 영상별 표와 별도 sheet)

| Column | 의미 |
|---|---|
| `pair_id` | 페어 식별자 (`comparison_results.id`) |
| `video_a_id`, `video_b_id` | 페어 영상 ID |
| `video_a_title`, `video_b_title` | 영상 제목 (운영자 가독성) |
| `video_a_professor`, `video_b_professor` | 교수자명 |
| `video_a_week`, `video_b_week` | 주차 (4-pattern 분류 입력) |
| `tier1_cosine_score` | tier1 자막 cosine 유사도 |
| `tier1_fp_hamming` | tier1 음향 지문 hamming 거리 |
| `tier1_fp_best_offset_seconds` | 음향 지문 best alignment offset |
| `tier2_subtitle_score` | tier2 자막 Jaccard 기반 score |
| `tier2_fingerprint_score` | tier2 음향 지문 score |
| `tier2_evidence_score` | blend 후 최종 evidence score |
| `subtitle_weight`, `fingerprint_weight` | blend 가중치 (현재 0.5/0.5) |
| `blend_input_enum` | BOTH / SUBTITLE_ONLY / FP_ONLY / NEITHER |
| `i6_longest_contiguous_seconds` | 가장 긴 연속 일치 구간 길이 (spec 024 enrichment) |
| `i7_distribution_dispersion` | 일치 구간 분포 분산도 (spec 024 enrichment, 짜깁기 vs 점진 업데이트 구분) |
| `i8_position_diversity` | 일치 구간 위치 다양성 (spec 024 enrichment) |
| `reuse_pattern` | 4 패턴 분류 (전체-같은주 / 일부-같은주 / 전체-다른주 / 일부-다른주, spec 024 enrichment) |
| `layer_attribution_json` | 어느 layer (A/B/C/D) 가 어떻게 작용했는지 (spec 024 enrichment) |
| `baseline_subtracted_length_seconds` | Layer B 가 차감한 일치 분량 (spec 024 enrichment) |
| `confidence` | high/medium/low 최종 등급 |
| `review_status` | 운영자 검토 상태 (UNREVIEWED/PENDING/CONFIRMED_DUPLICATE/FALSE_POSITIVE) |
| `run_id` | 산출 분석 run 식별자 |
| `evaluated_at` | 페어 평가 일시 |

##### Export surface (운영자 사용 방법)

다음 3 가지 형식 *모두* 제공 (spec 023 의 페어별 export 와 보완):

- **CSV**: `tube-scout reuse export --department nursing --format csv > nursing-2026-1학기.csv`
- **XLSX**: `tube-scout reuse export --department nursing --format xlsx --output nursing-2026-1학기.xlsx` (영상별 sheet + 페어별 sheet + run metadata sheet 3개)
- **SQLite view**: `data/<dept>/02_analyze/content/content_reuse.db` 안 view 1개 자동 생성 (`v_video_analysis_export`, `v_pair_analysis_export`) — 외부 도구 (DBeaver / Datasette) 직접 연결 가능

##### 의무 산출 시점

`tube-scout reuse analyze` 완료 시 자동 생성 (운영자 별도 명령 불필요). 또는 `tube-scout reuse export` 단독 명령으로 *기존 run 결과* 를 후처리 export.

---

### Stream V — 메트릭 산출 설명 문서 (★ 운영자 추가 요청 2026-05-24)

**Source**: 운영자 정확 인용 *"reuse 임을 판단하는데 사용하는 메트릭 값이 어떤 방식으로 산출되는지 설명하는 설명서가 필요합니다. 교무과 담당자에게 설명을 해 줘야 합니다."*

#### 운영자 facing 가치

교무과 직원이 *분류기 결과를 신뢰할지 결정* 할 때, *어떤 공식으로 어떤 값이 산출됐는지* 명확히 알아야 함. 현재 spec 023 의 보고서 surface 는 *raw 값* 만 노출하고 *공식 + 가중치 + 임계값 근거* 는 *별도 문서 없이* 운영자가 코드/CLAUDE.md 를 직접 읽어야 함.

#### 산출물 — `docs/reuse-metrics-guide.md` (운영자 facing 가이드)

다음 5 section 의무:

##### Section 1. 무엇을 분석하는가 (1 페이지 overview)

- 본 분석기는 *학과 안* 모든 강의 영상을 *두 개씩 묶어* 비교 (페어 분석)
- 각 페어에 대해 *자막* + *음향 지문* 두 가지 신호로 *얼마나 비슷한지* 측정
- 결과는 *high / medium / low* 3 등급으로 표시
- 4 가지 *재사용 패턴* (전체-같은주, 일부-같은주, 전체-다른주, 일부-다른주) 자동 분류 (spec 024)
- 교수별 *공통 어휘 (인사말 등)* 는 자동 제외 (spec 024 Layer B)

##### Section 2. 메트릭 표 — 산출 공식 + 의미 (가장 중요)

| 메트릭 | 약칭 | 공식 (이해 가능 수준) | 의미 |
|---|---|---|---|
| Cosine similarity | `tier1_cosine_score` | 두 영상 자막을 *의미 벡터* 로 변환 후 *코사인 유사도* 계산. 0 (전혀 다름) ~ 1 (의미 동일). | "자막의 *의미* 가 얼마나 비슷한가" — 같은 어휘 안 써도 의미 유사하면 높음 |
| Audio fingerprint hamming | `tier1_fp_hamming` | 두 영상 음향을 *지문 (작은 바이너리)* 로 변환 후 *비트 차이* 개수. 0 (완전 동일) ~ 큰 수 (전혀 다름). | "음향이 얼마나 같은가" — 같은 음원이면 0 또는 매우 작음 |
| Subtitle Jaccard score | `tier2_subtitle_score` | 두 자막을 *문장 단위 (segment)* 로 쪼개고, *공통 단어 비율* 평균. 0 ~ 1. | "자막 단어가 얼마나 겹치는가" — 음성 인식 오차 영향 받음 |
| Fingerprint align score | `tier2_fingerprint_score` | `1 - (음향 지문 비트 차이 / 짧은 쪽 비트 총수)`. 0 (전혀 다름) ~ 1 (완전 동일). | "음향이 얼마나 정렬되는가" — 시간 offset 보정 후 |
| Evidence score (blend) | `tier2_evidence_score` | `0.5 × subtitle_score + 0.5 × fingerprint_score`. 둘 다 있을 때만 계산. **둘 중 하나만 있으면 0** (AND 정책). | 두 신호 *모두 일치* 할 때만 의심도 높음 |
| Longest contiguous match | `i6_longest_contiguous_seconds` | 자막에서 *가장 긴 연속 일치 구간* 의 길이 (초). | "복사-붙여넣기 흔적" — 한 번에 이어지는 일치 |
| Distribution dispersion | `i7_distribution_dispersion` | 일치 구간들이 영상 전체에 *얼마나 균일하게* 분포하는지 측정. | "점진적 업데이트 (균일) vs 짜깁기 (편중) 구분" |
| Position diversity | `i8_position_diversity` | 일치 구간이 영상의 *도입부/중반/결말* 중 몇 곳에 존재하는지. 0 ~ 1. | "전반 일치 (점진적) vs 일부 시간대 집중 (짜깁기) 구분" |

##### Section 3. 가중치 — 왜 0.5 / 0.5 인가

```
evidence_score = 0.5 × subtitle_score + 0.5 × fingerprint_score
```

- **0.5 / 0.5 (현재 default)**: 자막과 음향을 *동등하게* 취급.
- **근거**: 자막 (의미적 신호) + 음향 (물리적 신호) 은 *상보적* 관계. 자막 단독은 ASR 오차 영향, 음향 단독은 음악/배경음 영향. 한쪽 가중치 높이면 그쪽 결함이 그대로 결과에 반영됨.
- **운영자 조정 가능**: 학과 특성에 따라 (예: ASR 품질이 매우 낮은 학과는 음향 가중치 ↑) `--subtitle-weight 0.3 --fingerprint-weight 0.7` flag 로 변경 가능 (spec 024 가 노출).
- **단일 신호 (AND 정책)**: 둘 중 하나가 부재하면 evidence_score = 0. *한쪽 신호만으로 high 분류 차단* — false positive 방지.

##### Section 4. 임계값 — high/medium/low 판정 기준

```
high   if evidence_score >= 0.75 AND evidence_score >= run-level p95
medium if evidence_score >= 0.60 AND evidence_score >= run-level p80
low    otherwise
```

| 등급 | 절대 임계값 (hard floor) | 분포 percentile | 의미 |
|---|---|---|---|
| **high** | ≥ 0.75 | 상위 5% | "재사용 강력 의심 — 우선 검토" |
| **medium** | ≥ 0.60 | 상위 20% | "재사용 의심 — 회의 검토" |
| **low** | < 0.60 | 그 외 | "재사용 가능성 낮음 — 검토 대상 아님" |

**기준값 근거**:
- `0.75 (high floor)`: 자막 + 음향 *둘 다 75% 일치* 시점부터 *자연스러운 강의 반복으로 보기 어려운* 임계값. 단순 인사말 + 매너리즘 (Layer B baseline) 만으로는 0.75 도달 불가능.
- `0.60 (medium floor)`: 부분 일치 (예: 40% 자막 + 80% 음향) 가능 영역. 회의 검토 필요.
- **Dynamic percentile (상위 5%/20%)**: *분포 collapse 시 hard floor 만으로는 모든 페어가 high* 가 되는 패턴 차단. 본 run 의 분포 상위에 있어야 분류.
- **두 조건 AND**: 절대값 + 분포 모두 만족해야 함. *cluster collapse* (분포 좁음) 시 보고서 상단에 *fail-mode warning* 자동 노출.

**기준값은 *운영자 조정 가능*** — `--high-cutoff 0.80 --medium-cutoff 0.65` CLI flag. 단 변경 시 *분포 + 기존 학과 데이터* 와의 일관성 검증 의무.

##### Section 5. 4-패턴 분류 + Layer A/B/C/D 의 의사결정 흐름 (spec 024)

다음 의사결정 트리 형식 그림:

```
페어 (영상A, 영상B) 입력
   │
   ▼
[ Layer A: 가장 긴 연속 일치 < 30초? → 자동 제외 (low) ]
   │
   ▼
[ tier1: cosine ≥ 0.55 OR hamming ≤ 50 ? → 통과 ]
   │
   ▼
[ tier2: subtitle + fingerprint 둘 다 있음? → 계산 ]
   │
   ▼
[ Layer B: baseline 어휘 차감 후 evidence_score 재계산 ]
   │
   ▼
[ Layer C: 일치율 60-75% + 분포 균일 + 위치 다양 → 점진적 업데이트, 등급 ↓ ]
   │       (분포 편중 또는 위치 낮음 → 짜깁기 의심, 등급 유지 또는 ↑)
   ▼
[ Layer D: 과거 운영자가 FALSE_POSITIVE 표시한 페어 → 자동 skip ]
   │
   ▼
[ 4-패턴 분류: 일치율 + 주차 비교 → 전체-같은주 / 일부-같은주 / 전체-다른주 / 일부-다른주 ]
   │
   ▼
[ 최종 등급: high / medium / low ]
```

##### 출판 형식

- **권위 위치**: `docs/reuse-metrics-guide.md` (Markdown).
- **부가 산출**: `docs/reuse-metrics-guide.pdf` (자동 변환, 회의 자료 인쇄 가능).
- **참조 link**: spec 023 의 `index.html` 보고서 상단에 *"메트릭 산출 방식 보기"* link 추가 → 가이드 문서 열기.
- **언어**: 한국어 중심 (운영자 facing), 코드 식별자만 영문.

---

### 추가 carry-over — Stream X 의 C 단계 짜깁기 detector 보강 (운영자 2026-05-24 추가 지적)

spec 011 권위의 Layer C *"점진적 업데이트로 보고 등급 낮춤"* 규칙은 단순 percentage (60-75%) 만으로 *짜깁기* 와 *점진 업데이트* 구분 불가. **i7_distribution_dispersion + i8_position_diversity + 시간 순서 보존도 (chromaprint best_offset 일관성)** 의 3 추가 지표 결합 필요:

| 시나리오 | 일치율 | i7 분산도 | i8 위치 다양성 | 시간 순서 | 자동 판정 |
|---|---|---|---|---|---|
| 점진적 업데이트 | 60-75% | 균일 (≥ 0.7) | 높음 (≥ 0.6) | 보존 | Layer C 적용 → 등급 ↓ |
| **짜깁기 (다른 영상 합성)** | 60-75% | 편중 (≤ 0.4) | 낮음 (≤ 0.3) | 비보존 | **Layer C 미적용 → 등급 유지 또는 강조** ★ |
| 의도적 재방송 (전체-다른주) | 80%+ | 균일 | 높음 | 보존 | reuse_pattern 분류 → 운영자 검토 |
| 무관한 영상 | < 30% | — | — | — | 자동 low |

Stream X 의 Layer C 구현 시 *위 4 시나리오 분류 logic* 반영 의무.

---

## Recommended `/speckit.specify` framing

1. **wave 분리 결정** (Stream X 단독 vs Stream X+Y+Z 묶음). 권장: Stream X
   단독 spec 023 + Stream Y/Z 묶음 spec 024.
2. **Stream X 의 Option A/B 결정** (Python 후처리 vs Rust worker 직접).
   권장: Option A.
3. **Stream X clarification round 진입** — §"Stream X 결정 surface" 8 항목
   을 `/speckit.clarify` 의 6 round 표면으로 분리.
4. **Stream X 의 baseline corpus seed 결정** — 교수별 baseline 의 *자동
   추출 vs 수동 등록* 정책. 운영자 워크플로우 surface 확정 필요.
5. **Stream Z 의 본 wave closure 게이트로 self-application** — spec 023
   closure 자체가 신규 게이트 (operator quickstart + destructive re-run)
   를 통과해야 함. *재귀 의무*.

---

## 우선순위 의사결정 (운영자 권위 의무)

| 결정 | 권장 | 대안 | 결정 시점 |
|---|---|---|---|
| Stream X 단독 wave vs 묶음 | 단독 (Stream X = spec 023, Stream Y/Z = spec 024) | 묶음 0.7.0 한 wave | `/speckit.specify` |
| Stream X layer 위치 | Option A (Python 후처리) | Option B (Rust worker 직접) | `/speckit.clarify` |
| Stream X baseline seed | 자동 추출 + 운영자 수동 보완 | 운영자 수동 등록 only | `/speckit.clarify` |
| 0.7.0 ship timing | spec 022 0.6.3 운영 1-2 주 안정화 관찰 후 | 즉시 진입 | `/speckit.specify` |
| Stream Y `--channel` 정식 제거 시점 | 0.7.0 동반 (spec 021 한 release 약속 만기) | 0.7.1 로 연기 | `/speckit.specify` |

---

## 본 시드 작성 직후의 첫 task (다음 session)

1. 운영자 0.6.3 1-2 주 안정화 관찰 (실제 운영자 흐름 + production state
   transition 의 *추가 carry-over 발견 surface* 확보).
2. 그 동안 spec 023 의 *Stream X clarification round* 입력 정리:
   - spec 011 권위 문서 재독 (`specs/011-reuse-fullstack-subtitle/`
     의 data-model + plan + research).
   - 4-pattern threshold + Layer A/B/C/D defense 가중치 + suspicion_score
     공식 + grade 매핑 의 *권위 정의 surface* 확정 (spec 011 안에 있는지
     운영자 협의 surface 인지).
3. 1-2 주 후 `/speckit.specify` 진입 — 본 시드 → spec 023 (Stream X
   단독) 으로 cutover. Stream Y/Z 는 spec 024 시드 별 작성.
