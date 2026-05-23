# Spec 023 — Authority Reconciliation Matrix

- **Date**: 2026-05-24
- **Branch**: `023-reuse-algorithm-trust`
- **HEAD at capture**: `ebb10fd`
- **Purpose**: spec 011 권위 (`specs/011-reuse-fullstack-subtitle/data-model.md`,
  `spec.md`) 의 *enrichment-as-confidence* 정의 vs spec 023 *current
  implementation* (raw 4-tier + NULL placeholder) 사이 *권위 정합 매트릭스*
  + spec 024 wave 인계 의무 항목 list.
- **권위 reference**:
  - `specs/011-reuse-fullstack-subtitle/data-model.md` lines 33-38, 197-202, 322-326
  - `specs/011-reuse-fullstack-subtitle/spec.md` FR-009 (reuse pattern classification)
  - `specs/023-reuse-algorithm-trust/spec.md` FR-B-1, SC-010
  - `specs/023-reuse-algorithm-trust/research.md` §R-6
- **Resolution**: **구현 정렬 (Constitution amendment 0)** — spec 011 권위
  enrichment 컬럼 정의는 *그대로 보존* + spec 023 은 *raw 4-tier 권위 보강
  + UI placeholder* 까지만 적재 + spec 024 wave 가 *enrichment 산출 의무*
  완료.

---

## 1. 권위 정합 매트릭스

본 매트릭스가 *FR-B-1* 의 *권위 mismatch 발견 시 결정 path 명시* 의무
+ *SC-010* 의 *권위 정합 산출물* 의무 충족.

| # | spec 011 권위 라인 | 권위 정의 | spec 023 current state | spec 024 deliverable | Resolution path |
|---|---|---|---|---|---|
| 1 | `data-model.md:33` | `i6_longest_contiguous_seconds REAL nullable` — I-6 가장 긴 연속 일치 구간 길이 (초) | `comparison_results.i6_longest_contiguous_seconds` 컬럼 *존재* (스키마 적재됨) but *NULL* (Rust worker 가 채우지 않음) | Rust worker 또는 Python 후처리 layer 가 `match_spans` row 들에서 *최장 연속 구간* 계산 → INSERT/UPDATE | **구현 정렬** (Constitution amendment 0) |
| 2 | `data-model.md:34` | `i7_distribution_dispersion REAL nullable` — I-7 일치 구간 길이 분포의 dispersion (stdev / cluster count 기반) | NULL | `match_spans` 길이 array 에서 stdev / cluster count 계산 | **구현 정렬** |
| 3 | `data-model.md:35` | `i8_position_diversity REAL nullable` — I-8 영상 timeline 의 early/middle/late 분산 (0~1 범위) | NULL | `match_spans` 의 `start_a_seconds` / `start_b_seconds` 정규화 후 3-bin 분산 | **구현 정렬** |
| 4 | `data-model.md:36` | `reuse_pattern TEXT nullable` — `'whole-same-week'` / `'scattered-same-week'` / `'whole-different-week'` / `'scattered-different-week'` / `NULL` (M-default) | NULL | 4-pattern 분류 알고리즘 (i6 threshold + week-equality flag) | **구현 정렬** + FR-009 (spec 011) 정합 회복 |
| 5 | `data-model.md:37` | `layer_attribution TEXT nullable` — JSON-encoded list (`[{"layer":"A","action":"excluded","reason":"contiguous<60s"},...]`) | NULL — admin UI 페어 상세 페이지 (FR-C-5) 가 *"미산출 (spec 024 wave 대기)"* placeholder 노출 | Layer A/B/C/D 알고리즘 적용 시점에 attribution JSON 생성 + UPSERT | **구현 정렬** |
| 6 | `data-model.md:38` | `baseline_subtracted_length_seconds REAL nullable` — Layer B 가 빼낸 일치 분량 (초). 0 이면 baseline 미작동 | NULL | Layer B baseline subtraction 알고리즘 (`baseline_corpus` 매칭 → match_spans 의 일치 분량 차감) | **구현 정렬** |
| 7 | `data-model.md:324` | "FALSE_POSITIVE ──(reanalysis)──→ FALSE_POSITIVE (재알림 안 함, Layer D 작동)" | spec 023 FR-C-9 의 *UI 레벨 visual demotion 만* 적용 — *algorithm-time skip/demote 미적용* (re-analysis 가 여전히 FALSE_POSITIVE 페어 비교 수행) | `reuse_analyze` orchestrator 에 `review_status='FALSE_POSITIVE'` 페어 *algorithm-time skip 또는 confidence demotion* 적재 | **구현 정렬** + spec 011 권위 의도 회복 |
| 8 | `spec 011 spec.md FR-009` | "MUST classify each pair into 4 reuse patterns using thresholds derived from I-6, I-7, week-equality flag" | NULL `reuse_pattern` 컬럼 + 4-pattern 분류 알고리즘 *미구현* — 본 wave 의 confidence 결정은 *raw 4-tier (cosine/fp_hamming/evidence/blend AND)* 만 사용 | i6/i7 적재 후 4-pattern 알고리즘 + `comparison_results.reuse_pattern` 적재 | **구현 정렬** (Constitution amendment 0 — 권위는 그대로 둠) |

**8/8 권위 mismatch 항목** 모두 *구현 정렬* path — Constitution amendment 0건.
spec 011 권위 enrichment 정의는 보존하고 spec 024 wave 가 *enrichment 산출
의무* 를 완료한다.

---

## 2. Resolution decisions

### 2.1 Constitution amendment count: **0**

spec 011 권위가 *enrichment 컬럼을 confidence 결정 의무 입력* 으로 정의했으나
spec 023 의 raw 4-tier 만 사용. 본 wave 는 **권위 mismatch 를 surface 명시**
+ **spec 024 wave 인계 의무 항목 list 적재** 까지가 *권위 정합 보존 + 운영자
가시성 보장* 의 최소 접점. Constitution amendment 없음.

### 2.2 spec 023 placeholder surface visible to operator

본 wave 의 *권위 mismatch placeholder surface*:

| Surface | 내용 |
|---|---|
| **Admin web UI 페어 상세 페이지** (`/admin/reuse/{dept}/pairs/{pair_id}`) | FR-C-5 의 *"Layer attribution: 미산출 (spec 024 wave 대기)"* placeholder 노출 (T040 + `reuse_pair_detail.html`) |
| **Static HTML report** (`projects/{job-id}/reuse-department/{alias}/index.html`) | spec 011 enrichment 컬럼 NULL → 보고서에 *"enrichment 미산출"* 또는 *NULL value visible* (T057 PASS) |
| **CSV/JSON export** (FR-C-8) | `i6/i7/i8/reuse_pattern/layer_attribution/baseline_subtracted_*` 컬럼이 *NULL value 그대로 export* (운영자 audit 가능) |
| **본 reconciliation report** | spec 011 권위 mismatch 의 *공식 인계 문서* — spec 024 wave 의 entry point |

### 2.3 spec 023 가 수행한 raw 4-tier 권위 보강

spec 011 권위 enrichment 가 *NULL* 인 상태에서도 spec 023 wave 는 *raw 4-tier
의 권위 정합* (R-4 fp_align min_len denom, R-5 blend AND policy, R-1 chunk +
max-pool, R-2 min-duration filter, B-1 match_spans 활성화) 까지 보강 완료 —
*권위 mismatch 의 영향 범위 축소* 한다.

---

## 3. spec 024 Wave 인계 List

본 list 는 spec 024 wave 의 *권위 정합 회복 의무 항목* (FR-B-1 + spec 011
권위 의도 정합).

### 3.1 Enrichment 산출 의무 (8 항목)

1. **Layer A length cut 적용**
   - 권위: spec 011 data-model.md §11.1 — `i6 < threshold` 페어 *excluded*
   - 의무: `i6_longest_contiguous_seconds` 계산 후 threshold (default: 60s,
     `reuse_runs.threshold_distribution_json` 에 percentile 기반 또는
     운영자 override 의무) 미만 페어 *exclude* + `layer_attribution` 에
     `{"layer":"A","action":"excluded","reason":"contiguous<60s"}` 적재

2. **Layer B baseline subtraction**
   - 권위: spec 011 data-model.md §4 (baseline_corpus) + §11.1 (Layer B)
   - 의무: `baseline_corpus` 의 `phrase_normalized` 매칭 → `match_spans` 의
     일치 분량에서 baseline 일치분 차감 → `baseline_subtracted_length_seconds`
     적재 + `pre_subtraction_i2` / `pre_subtraction_i6` audit 컬럼 적재
   - 의존: `BaselineCorpusSeed.weight` semantic 회복 (Phase 5 design
     decision 3 carry-over, `reuse_review.register_baseline_seed` 의 weight
     필드 `occurrences` 와 정합 검토 필요)

3. **Layer C grade cut**
   - 권위: spec 011 spec.md FR-013 (60-75% identity → demote to moderate/normal)
   - 의무: blend AND policy 결과 + i2 identity ratio 기반 grade 산출 +
     `comparison_results.grade` 컬럼 적재 (현재 NULL)

4. **Layer D algorithm-time 적용**
   - 권위: spec 011 data-model.md:324 — *재분석 시 Layer D 작동* (FALSE_POSITIVE
     skip / demote)
   - 의무: `reuse_analyze` orchestrator 의 페어 iteration 시 *review_status
     읽기 + FALSE_POSITIVE 페어 skip 또는 confidence demotion* + `layer_attribution`
     에 `{"layer":"D","action":"demoted","reason":"review_status=FALSE_POSITIVE"}` 적재
   - spec 023 의 FR-C-9 는 *UI 레벨 visual demotion 만* — *algorithm-time
     적용은 spec 024 의무*

5. **i6_longest_contiguous_seconds 채움**
   - `match_spans` 의 length_seconds array 에서 max 추출 + 인접 span merge
     (window threshold 적용) 후 최장 contiguous 계산
   - Rust worker 또는 Python 후처리 layer 결정 spec 024 wave 안에서

6. **i7_distribution_dispersion 채움**
   - `match_spans` 의 length_seconds array 의 stdev + cluster count 기반
     dispersion metric (스펙: stdev / count 또는 IQR / median — spec 024 결정)

7. **i8_position_diversity 채움**
   - `match_spans` 의 `start_a_seconds` / `start_b_seconds` 를 영상 duration
     으로 정규화 → early (0-0.33) / middle (0.33-0.67) / late (0.67-1.0)
     3-bin counts → diversity = (3 bin 중 nonzero count) / 3 (또는 entropy 기반)

8. **reuse_pattern 4-pattern 분류**
   - i6 threshold + week-equality flag 사용 (spec 011 spec.md FR-009)
   - 4 결과: `whole-same-week` / `scattered-same-week` / `whole-different-week` /
     `scattered-different-week`
   - 의존: `videos_meta` 또는 `parsed_titles` 에서 *주차 (week)* 정보 read

### 3.2 Schema cleanup 의무 (1 항목)

9. **`comparison_results.span_info_json` transitional cache column 제거**
   - spec 023 Q1 결정 (transitional 보존, spec 024 cleanup) — `match_spans`
     테이블이 production stable 1 release 후 column 제거 + 마이그레이션
     (`v8.sql` 또는 `spec-024 v1` stamp)
   - 의존: spec 023 의 `match_spans` 적재가 *최소 1 production wave* 동안
     안정 운영 확인 후

### 3.3 권위 mismatch 해소 의무 (1 항목, meta)

10. **suspicion_score / grade 산출 + 운영자 facing surface**
    - 권위: spec 011 spec.md FR-014 (suspicion_score) + FR-013 (grade)
    - 현재 NULL — *프로젝트 본질 가치 deliverable* (학과 운영자 facing 의
      *종합 등급 + 의심 점수*) 미작동
    - spec 022 closure board §11 의 *2-step plan* 의 *Step 2* 와 동일 의무

---

## 4. spec 023 closure 와 본 reconciliation 의 관계

- 본 reconciliation report 는 `reports/spec023-closure-board.md` 의 Final
  판정 table 의 *Algorithm trust gate / Operator narrative-acceptance gate
  / Destructive re-run gate / Scale safety post-closure target* 4 신규
  게이트와 **독립적** — closure board 는 *spec 023 wave 자체의 deliverable
  검증*, 본 reconciliation 은 *권위 정합 mismatch 의 인계 문서*.
- spec 023 closure 가 *PASS* 라도 본 reconciliation 의 8 항목은 *spec 024
  wave 의 의무* 로 남는다. spec 023 의 *raw 4-tier 권위 보강* 까지가 본
  wave 의 active scope.
- spec 024 wave 의 *closure board* 가 본 reconciliation 의 8 항목을
  *resolution 검증 row* 로 적재해야 함 (spec 023 의 carry-over 가
  spec 024 의 deliverable 로 closure 되는 trace).

---

## 5. 참조

- spec 023 spec: `specs/023-reuse-algorithm-trust/spec.md` (§ FR-B-1, SC-010)
- spec 023 research: `specs/023-reuse-algorithm-trust/research.md` (§R-6)
- spec 023 closure board: `reports/spec023-closure-board.md`
- spec 011 권위:
  - `specs/011-reuse-fullstack-subtitle/data-model.md` (§§2, 7, 11.1, 11.2, 12)
  - `specs/011-reuse-fullstack-subtitle/spec.md` (FR-009, FR-013, FR-014)
- spec 022 closure board (2-step plan §11 — 본 reconciliation 의 동기):
  `reports/spec022-closure-board.md` §11
- 본 reconciliation: `reports/spec023-authority-reconciliation.md`
