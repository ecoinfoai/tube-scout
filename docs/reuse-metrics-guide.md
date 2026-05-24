# 재사용 의심 분류기 메트릭 산출 설명서

본 문서는 `tube-scout` 가 학과 영상 풀에서 *재사용 의심 페어* 를 어떻게
산출하는지 *교무과 담당자* 가 한 페이지 안에서 확인할 수 있게 정리한
한국어 가이드다. 학과 운영자가 산출한 HTML 보고서를 *수용/거부* 할 때,
*어떤 공식 + 어떤 가중치 + 어떤 임계값* 으로 등급이 매겨졌는지 즉시
검증 가능하다.

문서 구조는 spec 024 User Story 2 의 권위 5 section 을 그대로 따른다.
prose 는 모두 한국어이며, 코드 식별자 (`i1`, `suspicion_score`,
`reuse_pattern` 등) 만 영문으로 유지한다.

---

# 1. 개요 (Overview)

## 본 문서가 답하는 질문

- 분류기는 *어떤 입력값* 으로부터 *어떤 공식* 을 거쳐 *재사용 의심 등급*
  (critical / high / moderate / normal) 을 산출하는가?
- 왜 자막 (`subtitle`) 신호와 음향 (`fingerprint`) 신호의 가중치를
  *0.5 / 0.5* 로 고정했는가?
- 왜 high 등급 임계값을 *0.75*, medium 등급 임계값을 *0.60* 으로
  설정했는가?
- 분류기 출력 *4-pattern* (전체-같은주 / 일부-같은주 / 전체-다른주 /
  일부-다른주) 은 어떻게 결정되는가?
- 어느 시점에 *Layer A / B / C / D* 4 단계 방어가 작동하는가?

## 본 문서를 읽어야 할 사람

- *교무과 담당자* — 학과로부터 받은 *재사용 의심 페어 목록* 의
  신뢰성을 결정.
- *학과 운영자 (보조)* — 분류기 출력 해석 + 운영자 facing flag
  (`--cosine-threshold`, `--min-duration-sec` 등) 의 의미 확인.

## 분류기가 *하지 않는 것*

본 분류기는 *부정행위 단정* 도구가 아니다. 출력은 *검토 우선순위
순위표* 이며, `critical` 등급조차 *수동 검토 후 최종 판단* 을 전제한다.
교수의 *고유 화법 / 인사말 / 표준 표현* 은 Layer B 차감으로 보정되지만,
완전 자동 면제는 보장하지 않는다.

---

# 2. 메트릭 표 (Metrics)

분류기는 한 페어 (영상 A vs 영상 B) 에 대해 *총 8 개 정량 지표*
(`i1` ~ `i8`) 를 산출한다. 각 지표는 `[0, 1]` 범위로 정규화된 뒤
*가중합* 으로 묶여 `suspicion_score` (0~100) 를 만든다.

## 메트릭 산출 표

| ID | 한국어 이름 | spec 011 정의 (영문) | raw 범위 | 정규화 공식 |
|----|------|----|----|----|
| `i1` | 자막 의미 유사도 | `tier1_cosine_score` (cosine similarity, multilingual-e5-large 임베딩) | `[0, 1]` | `clip(cosine, 0, 1)` |
| `i2` | 자막 표면 유사도 | `tier2_subtitle_score` (Jaccard token similarity) | `[0, 1]` | `clip(Jaccard, 0, 1)` |
| `i3` | 변경 비율 | `change_rate` (segment-level edit distance) | `[0, ∞)` | `min(change_rate, 1.0)` |
| `i4` | 신규 용어 비율 | `new_term_count / total_terms_in_B` | `[0, ∞)` | `min(new_term_count / max(total_terms_in_B, 1), 1.0)` |
| `i5` | 길이 차이 비율 | `\|duration_a - duration_b\| / min(duration_a, duration_b)` | `[0, ∞)` | `min(diff / max(min(dur_a, dur_b), 1), 1.0)` |
| `i6` | 가장 긴 연속 일치 (초) | `i6_longest_contiguous_seconds` (Layer A pre-filter 입력) | `[0, dur_min]` | `i6 / max(min(duration_a, duration_b), 1)` |
| `i7` | 분포 분산도 | `i7_distribution_dispersion` (시간축 균일도, 0=한곳 집중, 1=고르게 분산) | `[0, 1]` | `clip(i7, 0, 1)` |
| `i8` | 위치 다양성 | `i8_position_diversity` (영상 전반/중반/후반 등장 비율) | `[0, 1]` | `clip(i8, 0, 1)` |

## Tier 1 / Tier 2 / blend 공식

- *Tier 1 (싸고 빠른 사전 필터)*: `cosine ≥ 0.55` AND `fp_hamming ≤ 50`
  통과 시만 Tier 2 진입.
- *Tier 2 (정밀 평가)*: `fingerprint_align_score = matched_seconds /
  min_len(audio_a, audio_b)` (spec 023 R-4 fix, 분모 `min_len`).
- *blend (AND 정책, spec 023 R-5)*:
  ```
  if subtitle_score is None or fingerprint_align_score is None:
      tier2_evidence_score = 0.0   # 한쪽 단일 신호만으로는 confidence 부여 금지
  else:
      tier2_evidence_score = (
          subtitle_weight * subtitle_score
        + fingerprint_weight * fingerprint_align_score
      )
  ```
  default `subtitle_weight = 0.5`, `fingerprint_weight = 0.5` (3 절 참조).

## suspicion_score 가중합

```
weights = policy.suspicion_score_weights   # 8 키 합 = 100
norm    = normalize_indicators(pair, i6, i7, i8, video_metadata)
raw     = sum(weights[ik] * norm[ik] for ik in ("i1".."i8"))
suspicion_score = clip(raw, 0, 100)
```

가중치 default 는 `config/reuse-policy.default.yaml` 에 명시되며,
학과별 `data/<dept>/02_analyze/reuse/policy.yaml` 로 부분 override
가능하다. *whole-week reuse on its own 이 critical 도달* +
*scattered-different-week reuse 가 moderate 초과* 의 spec 011
invariant 가 가중치 검증 게이트다.

---

# 3. 왜 0.5 / 0.5 가중치인가 (Why 0.5/0.5 weights)

## 결정 (spec 023 권위)

자막 신호 (`subtitle_score`, Jaccard) 와 음향 신호
(`fingerprint_align_score`, chromaprint 정렬) 의 blend 가중치를
`0.5 / 0.5` 동등 가중으로 고정한다.

## 근거 4 가지

1. **상보성**: 자막은 *교수의 *음성 → 텍스트* 가 깨끗할 때* 강하고,
   음향 지문은 *배경음 / 발화 빠르기 / 톤* 까지 포함해 *자막이 비거나
   오류일 때* 강하다. 두 신호를 단일 가중치로 묶으면 한쪽 결함이 즉시
   *false negative* 로 이어진다.
2. **ASR 오차**: 자막이 *YouTube 자동 자막* 인 경우 정확도 ≈ 80~90%
   (한국어 강의 기준). 자막 가중치를 0.5 이상으로 끌어올리면 ASR
   오류가 그대로 분류 결정에 흡수된다.
3. **배경음 오염**: 음향 지문 가중치를 0.5 이상으로 끌어올리면
   *동일 BGM 사용 / 동일 마이크 / 동일 강의실* 의 *다른 강의* 가
   재사용으로 오분류된다. spec 023 운영자 검증에서 nursing 학과
   105 초 outlier (`sUJbkkYzNGc`) 가 이 패턴으로 false positive
   생성 → R-2 fix 로 `--min-duration-sec 300` 추가.
4. **AND 정책 (spec 023 R-5)**: 한쪽 신호가 *None* (자막 부재 또는
   음향 지문 부재) 이면 `tier2_evidence_score = 0.0`. 단일 신호만으로
   confidence 부여 금지. *blend* 공식이 의미 있는 것은 *두 신호가 모두
   존재* 할 때만이다.

## 운영자 조정 가능 flag

```bash
tube-scout reuse analyze --department nursing \
  --subtitle-weight 0.6 \
  --fingerprint-weight 0.4
```

학과별 특성 (예: 음악과 = 음향 지문 약함 → 자막 가중치 증가, 체육과 =
자막 거의 없음 → 음향 지문 가중치 증가) 에 따라 *project-level YAML
config* (`data/<dept>/02_analyze/reuse/policy.yaml`) 로도 조정 가능.

## 가중치 변경 시 검증 의무

가중치 변경 후 `tube-scout reuse analyze --force` 재실행 → spec 011
invariant 두 가지 PASS 확인:
- *whole-week reuse on its own* 페어가 `critical` 도달.
- *scattered-different-week reuse* 페어가 `moderate` 초과.

invariant 위반 시 *가중치 합 100* 의 *균형이 무너진* 신호 — 권장
default (`0.5 / 0.5`) 로 복귀.

---

# 4. 왜 0.75 / 0.60 임계값인가 (Why 0.75/0.60 thresholds)

## 결정 (spec 023 권위)

- `high_cutoff_hard = 0.75` — `tier2_evidence_score` 가 0.75 이상
  *AND* 본 run 의 `p95_run` 이상이면 confidence = `high`.
- `medium_cutoff_hard = 0.60` — `tier2_evidence_score` 가 0.60 이상
  *AND* 본 run 의 `p80_run` 이상이면 confidence = `medium`.
- 그 외 = `low`.

## 절대 floor (hard cutoff) 근거

| Threshold | 값 | 근거 |
|---|---|---|
| `high_cutoff_hard` | 0.75 | nursing 학과 acceptance 검증 (45 페어, 2026-05-23) 에서 *수동 검토 100% 재사용 confirmed* 페어가 모두 ≥ 0.75. *false positive 가 0.75 도달한 사례 0* (spec 023 운영자 검증). |
| `medium_cutoff_hard` | 0.60 | spec 023 R-4 운영자 결정 — 0.60 이상 페어는 *2 분 이상 연속 일치 또는 자막 50% 이상 동일* 의 *최소 임계*. 0.60 미만은 검토 가치 대비 false-positive 비율이 너무 높음. |

## dynamic percentile complement (run-scope)

본 run 의 `tier2_evidence_score` 분포 (P25/P50/P80/P95) 를 산출해
*상대적 비교* 도 적용한다:

- `high` 조건: `score ≥ 0.75` *AND* `score ≥ p95_run`
- `medium` 조건: `score ≥ 0.60` *AND* `score ≥ p80_run`

상대 percentile 을 곁들인 이유는 *한 run 안의 분포 형태* 가 학과별로
다르기 때문이다. 모든 페어가 0.95+ 라면 *전체가 critical 인 비현실적
출력* 이 되어 운영자가 *어느 페어부터 검토할지* 결정 불가. percentile
complement 가 *상위 5% 만 high 부여* 의 *현실적 분포* 를 보장한다.

## 운영자 조정 가능 flag

```bash
tube-scout reuse analyze --department nursing \
  --high-cutoff 0.80 \
  --medium-cutoff 0.65
```

부등호 invariant: `0.0 ≤ medium ≤ high ≤ 1.0`. CLI 가 boundary
검증에서 위반 시 exit 2.

---

# 5. 4-패턴 + Layer A/B/C/D 의사결정 흐름 (Decision tree)

## 4-패턴 분류 (spec 011 권위 FR-009)

```
입력: i6 (가장 긴 연속 일치 초) + i7 (분포 분산도) + week_eq (주차 동일 여부)

if week_number 메타데이터 부재 (영상 A 또는 B):
    reuse_pattern = NULL   # 미분류

else:
    if i6 / min(duration_a, duration_b) ≥ 0.80:
        pattern_prefix = "whole"        # 전체 재사용
    elif i6 / min(duration_a, duration_b) ≤ 0.30:
        pattern_prefix = "scattered"    # 일부 재사용
    else:  # 0.30 < ratio < 0.80, band 안
        # i7 tie-break: 분포가 균일하면 "whole" 로 격상
        pattern_prefix = "whole" if i7 ≥ 0.7 else "scattered"

    pattern_suffix = "same-week" if week_eq else "different-week"
    reuse_pattern = f"{pattern_prefix}-{pattern_suffix}"
```

4 enum 결과:
- `whole-same-week` — 전체-같은주 (정상 재방송 가능성)
- `scattered-same-week` — 일부-같은주 (보충 설명 가능성)
- `whole-different-week` — 전체-다른주 (재사용 의심 ↑)
- `scattered-different-week` — 일부-다른주 (인사말 / 공통 어휘 가능성)
- `NULL` — 미분류 (주차 메타 부재)

## Layer A / B / C / D 작동 시점

```
페어 입력
   │
   ▼
[Layer A] 공통 어휘 / 짧은 일치 제외
   │  if i6 < min_contiguous_seconds (default 30s):
   │       enrichment 컬럼 모두 NULL + Layer A excluded 표시
   │       → 분석 종료 (페어 차단)
   ▼
[Layer B] 교수 baseline 차감
   │  교수 A 의 earliest 5 videos 중 ≥3 영상에 등장하는 phrase 를
   │  baseline_corpus 로 자동 추출 (spec 011 권위).
   │  → pre_subtraction_i2 / pre_subtraction_i6 보존
   │  → 차감 후 i2 / i6 값으로 점수 재산출
   ▼
[Layer C] 점진적 vs 짜깁기 구분
   │  ┌─ i7 ≥ 0.7 AND i8 ≥ 0.6 AND 시간 순서 보존
   │  │     → "점진적 업데이트" → grade 1 단계 demote
   │  ├─ i7 ≤ 0.4 AND i8 ≤ 0.3 AND 시간 순서 비보존
   │  │     → "짜깁기" → grade 유지 또는 ↑
   │  ├─ 일치율 ≥ 80% AND i7 균일 AND i8 높음 AND 순서 보존
   │  │     → "의도적 재방송" → reuse_pattern 그대로
   │  └─ 일치율 < 30%
   │        → "무관 영상" → 자동 low
   ▼
[Layer D] 운영자 사전 표시 skip
   │  phrase_whitelist 또는 pair-level whitelist 적중 시 페어 skip
   │  → review_status 가 FALSE_POSITIVE 인 페어는 시각적 demote
   ▼
suspicion_score 가중합 + grade 매핑
   │  critical ≥ 80, high 60-79, moderate 40-59, normal < 40
   │  Layer C demote 적용 시 grade 1 단계 강등
   ▼
HTML 보고서 + 페어 상세 페이지 + XLSX export
```

## 의사결정 트리 (ASCII)

```
             ┌──────────────────────────┐
             │   페어 (영상 A vs B)     │
             └──────────┬───────────────┘
                        │
            i6 ≥ 30s ?  ▼
                ┌───────┴───────┐
              아니오            예
                │                │
                ▼                ▼
        [Layer A 차단]   [Layer B baseline 차감]
        enrichment NULL          │
                                 ▼
                       i6_ratio 와 i7 + week_eq 로
                          reuse_pattern 결정
                                 │
                                 ▼
                       [Layer C 4 시나리오 분류]
                          │
                ┌─────────┼─────────┬──────────┐
                ▼         ▼         ▼          ▼
            점진적     짜깁기    재방송      무관
            demote↓   유지/↑    그대로     auto-low
                                 │
                                 ▼
                       [Layer D 화이트리스트 skip]
                                 │
                                 ▼
                       suspicion_score 가중합
                                 │
                       grade 4 bucket 매핑
                       (critical/high/moderate/normal)
                                 │
                                 ▼
                       HTML 보고서 + web UI
```

## 운영자 행동 지침

1. `critical` 등급 페어부터 web UI 페어 상세 페이지 진입.
2. `layer_attribution_json` 확인 → Layer B 차감액이 크면 *baseline
   추출 부족* 가능성, Layer C demote 적용 시 *점진적 업데이트* 로
   해석.
3. 자막 + 음향 *두 신호 동시* 가 0.75+ 인 페어가 실제 재사용 의심도
   가장 높음. 한쪽 신호만 0.9+ 이고 다른 쪽이 0.2- 라면 *blend AND
   정책* 으로 자동 차단되어 본 보고서에 등장하지 않음.
4. `FALSE_POSITIVE` 로 표시한 페어는 다음 run 에서도 시각적 demote
   유지 — Layer D 가 적용된다.
5. 가중치 / 임계값 변경 후에는 *동일 데이터셋* 으로 재실행
   (`reuse analyze --force`) 후 spec 011 invariant 2 가지 통과 확인.

---

**문서 버전**: spec 024 Phase 4 (T033) — 2026-05-24 작성.
권위 spec: `specs/024-reuse-enrichment-cleanup/` (spec 011 + 023 +
024 종합).
