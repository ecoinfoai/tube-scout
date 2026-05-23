# spec 023 — Reuse 비교 알고리즘 신뢰성 + Confidence 정합 + 보고서 추적성 (긴급)

**Date**: 2026-05-23
**Priority**: ★ critical (0.6.3 production 운영 시작 직후 발견된 *프로젝트
가치 위기*).
**Target release**: 0.7.0 MINOR (algorithm + scoring + report 추적성
재설계) — 단 *부분 surgical fix* 는 0.6.4 PATCH 로 빠른 ship 가능.

## Why this wave is urgent

운영자가 spec 022 0.6.3 master 머지 직후 `uv run tube-scout reuse analyze
--department nursing` 산출 결과를 직접 검증 (10 영상 / 45 페어). HTML
보고서의 *의심쌍 상위 표* 가 다음 패턴을 노출:

1. **운영자가 일부러 복붙한 페어** (정신간호학 6/7 주차 DUPTEST00001 ↔
   j4wJbRxcAQA): cosine=1.000, fp_hamming=0, evidence=1.000, high — 정상.
2. **전혀 다른 교과목/교수 영상 7 페어** (예: 허제은 / 임경민 / 장준희
   영상들, 모두 `sUJbkkYzNGc` outlier 영상과 paired): cosine 0.823~0.855,
   fp_hamming 334K~781K, **evidence 0.985~0.994, high** — 운영자 *납득
   불가*. 자막 + 음성 모두 *전혀 다른 강의*.
3. **45/45 페어 모두 high 또는 medium** (low=0). 즉 *임의 영상 페어가
   모두 의심 대상* — 분류기 의미 0.

**근본 진단**: 운영자 nursing 10 영상 + 1 short outlier (`sUJbkkYzNGc`,
105 초 짧은 영상) 데이터셋 직접 검증 결과 **5 개 algorithm-level 결함**
가시화. 2,000+ 영상 scale 에서 *짧은 영상 1 개당 ~1,999 false positive*
가 *수학적으로 보장*. 프로젝트 가치 (학과 강의 재사용 탐지) 의 핵심
deliverable 인 *분류기 신뢰성* 가 *현재 0 에 가까움*.

본 wave 는 spec 022 closure 직후 *원래 spec 023 으로 예정됐던
enrichment 작업* (spec 011 의 4-pattern + Layer defense + grade) 의
**prerequisite** — *raw 4-tier score 자체가 신뢰 가능* 해진 후에만
*enrichment* 가 의미. 따라서 enrichment 작업은 **spec 024 로 이관**
(`idea/idea-spec024-analysis-enrichment-and-stream-b-cleanup.md`).

## Reference memory (필수 권위 surface)

- **운영자 검증 데이터**: `data/nursing/02_analyze/content/content_reuse.db`
  의 *세 번째 run* (`08369f27-…`, 2026-05-23 21:59:50 KST) 결과 + `reuse
  status` 표 (3 runs 모두 `status='success'`).
- **알고리즘 결함 진단**: 본 시드의 §"진단 evidence" 참조. 운영자 실제
  10 영상 + `sUJbkkYzNGc` short outlier 데이터셋 검증.
- **Rust worker 코드**: `rust/crates/tube-scout-reuse/src/tier2.rs`
  (특히 lines 60-160 의 evaluate_pair + blend + label_for + lines 300-326
  의 fingerprint_align_score).
- **embedding 코드**: `src/tube_scout/services/reuse_embed.py` (특히
  lines 90-120 의 `_read_transcripts` + lines 175-180 의 `passage:` prefix
  + `encoder.encode(...)` 호출).
- **spec 011 권위 정의**: `specs/011-reuse-fullstack-subtitle/{spec.md,
  data-model.md,plan.md,research.md}` — *score 정의 + threshold + 보고서
  surface 약속 권위*. 본 시드 진행 전 *재독 의무*.
- **spec 019 권위 정의**: `specs/019-reuse-rust-worker/{spec.md,
  contracts/,data-model.md}` — Rust worker 의 *blend 약속 + 4-tier raw
  적재 contract*. *재독 의무*.
- **spec 022 closure board**: §3.4.5/§3.4.6 운영자 zero-base + destructive
  re-run 게이트 — *본 wave 의 closure 게이트 의무화 surface*.
- **F13 hand-off**: `reports/spec022-handoff-20260523-v2.md` — schema
  migration v6 결정 패턴 (spec name PK 충돌 회피).

---

## 진단 evidence (운영자 nursing 10 영상 + `sUJbkkYzNGc` short outlier)

### Evidence 1 — fingerprint_align_score 분모 결함

`rust/crates/tube-scout-reuse/src/tier2.rs:317-326`:

```rust
fn fingerprint_align_score(a: &[u8], b: &[u8]) -> f64 {
    let max_len = a.len().max(b.len());      // ← *긴* 쪽 분모
    let dist = sliding_hamming(a, b) as f64;  // ← *짧은* 쪽만 비트 비교
    let max_bits = (8 * max_len) as f64;
    (1.0 - dist / max_bits).clamp(0.0, 1.0)
}
```

`sliding_hamming(a, b)` 의 *최대* 출력 = `8 × min_len`. 분모 = `8 × max_len`.
짧은 fingerprint 와 긴 fingerprint 비교 시 `dist / max_bits ≤ min_len / max_len`
→ `score ≥ 1 − min_len/max_len`.

**`sUJbkkYzNGc` (1,871 bytes) vs `3ZrurYMmUrI` (56,155 bytes)**:
- `dist` 최대 = 8 × 1871 = 14,968 bits
- `max_bits` = 8 × 56155 = 449,240 bits
- `score` 상한 = 1 − 14968/449240 = **0.967**
- 의미: *완전히 무작위 비트 차이* 여도 score ≥ 0.967.

운영자 검증 표의 7 high evidence 페어 중 5 페어가 `sUJbkkYzNGc` 와 paired
— 모두 본 결함으로 *수학적으로 설명됨*.

### Evidence 2 — blend `(None, Some)` single-signal path

`rust/crates/tube-scout-reuse/src/tier2.rs:147-153`:

```rust
fn blend(subtitle: Option<f64>, fingerprint: Option<f64>) -> f64 {
    match (subtitle, fingerprint) {
        (Some(s), Some(f)) => SUBTITLE_WEIGHT * s + FINGERPRINT_WEIGHT * f,
        (Some(s), None) => s,
        (None, Some(f)) => f,                // ← fp 단일 통과
        (None, None) => 0.0,
    }
}
```

운영자 검증 표의 7 high evidence 페어 모두 `span_info_json = []`. 이는
*subtitle_score_and_spans* 가 *spans 없음* + *score 0* 또는 *None* 으로
treat 됐다는 신호. `(None, Some(fp))` path 진입 → evidence = fp_score
*단일 신호 만으로 high* 분류.

자막 신호가 *충분히 다르다* 는 정보가 *blend 에 못 들어감*. spec 011 의
다중 신호 *AND* / *gating* 약속 위배 의심 (spec 011 권위 재독 의무).

### Evidence 3 — e5-large embedding cluster collapse

운영자 검증 데이터 (45 페어):

| 통계 | 값 |
|---|---|
| `tier1_cosine_score` min | 0.818 |
| `tier1_cosine_score` max | 1.000 |
| `tier1_cosine_score` mean | 0.861 |
| `tier1_cosine_score` median | 0.857 |
| tier1 threshold (default) | 0.55 |
| **tier1 통과율** | **45/45 = 100%** |

`reuse_embed.py:113` 의 `full = " ".join(parts)` 가 326 segment 자막을
*단일 string* 으로 concat → e5-large max input 512 token (≈1500 chars)
→ caption 11~19K chars → **80~92% truncate**.

단 첫 1500 chars 의 *Jaccard overlap* 직접 측정 결과 0.016~0.058 (단어
set 으로 영상 별 충분히 다름). 즉 *자막 자체* 는 e5-large 가 *의미적
차별화* 못함 → cluster collapse. tier1 threshold 0.55 가 *현실 분포의
하한 0.818* 보다 낮아 *tier1 filter 역할 부재*.

### Evidence 4 — span 없이 high 분류

`comparison_results.span_info_json` = `[]` 인 페어 7건 모두 `confidence =
'high'`. spec 011 `data-model.md` 의 `match_spans` 테이블 + `MatchSpan`
entity 정의 = *재사용 영역의 위치 evidence*. span 없이 *high* 는 spec
011 *권위* 와 위배 의심.

### Evidence 5 — 짧은 영상 minimum duration filter 부재

`sUJbkkYzNGc`:
- duration = 105 초 (1 분 45 초)
- caption = 312 chars / 9 segments (`"네 8주차이고 여러분들이 연구 세미나가
  진도가 지금 다 나간 상황이기 때문에..."` — *과제 안내성 짧은 영상*)
- fingerprint = 1871 bytes (다른 영상의 ~3%)

이 영상은 *재사용 탐지 대상이 아님* (강의 영상이 아니라 *공지 영상*). 단
현재 pipeline 은 *모든 영상* nC2 페어링. 운영자 결정: *minimum duration
≥ N 분* filter 또는 *영상 유형 분류* (강의/공지/홍보) 의무.

### Evidence 6 — 보고서 추적성 부재 (운영자 지적)

운영자 직접 인용: *"A, B 두 영상이 비슷하다고 했는데 무엇을 근거로 비슷
하다고 하는지 궁금한데"*.

현재 HTML 보고서 surface:
- 페어 list + cosine + evidence + confidence — *raw score 만 노출*
- *자막 어느 segment 가 일치?* — 부재 (`span_info_json = []` + 보고서가
  표시 안 함)
- *음향 어느 구간이 일치?* — 부재 (sliding_hamming 의 best offset 정보
  부재)
- *blend 의 subtitle / fingerprint weight + 각 raw 값?* — 부재
- *Layer A/B/C/D attribution* — 부재 (spec 011 enrichment 컬럼 NULL)
- *baseline 빼기 전/후 비교* — 부재

→ 운영자가 *왜 비슷한가* 물을 때 답변 surface 0.

---

## Problem (3 stream)

### Stream A — Algorithm trust (★ critical)

운영자 evidence 1+2+3+4+5 = *raw 4-tier 산출* 자체가 부정확. 영상 페어
입력으로 들어가는 *4 단계* (embedding source → tier1 cosine → tier2
subtitle/fingerprint → blend → label) 의 *각 layer 결함* 매핑:

| 결함 | 위치 | 영향 |
|---|---|---|
| **A-1**: embedding 단일 vector + truncate (e5-large 512 token) | `reuse_embed.py:113,175-180` | cluster collapse, tier1 filter 무력화 |
| **A-2**: fp_align_score 분모 `max_len` | `tier2.rs:319` | 짧은 fp 의 score inflation (≥0.967) |
| **A-3**: blend `(None, Some)` 단일 신호 path | `tier2.rs:150` | subtitle 없이 fp 만으로 high |
| **A-4**: HIGH_CUTOFF = 0.75 단일 threshold | `tier2.rs:86` | e5 + fp inflation 분포에서 *모든 페어 high* 결과 |
| **A-5**: minimum duration filter 부재 | tier1 진입 전 pipeline | 짧은 영상 outlier 가 *전체 영상* 과 paired |
| **A-6**: span_info_json=[] high 분류 | spec 011 권위 vs 현재 구현 mismatch | spec 위반 의심 |

#### Stream A 처리 방향 (clarification 의무)

| 결정 | Option A | Option B | Option C |
|---|---|---|---|
| embedding 단위 | **chunk + max-pool** (overlap-stride 256 token chunks, max cosine across chunks) | segment-level embedding (caption segment 단위 + cosine matrix) | 영상 전체 → 단일 vector 유지 + *다른 모델* (예: `klue/roberta-large` 한국어 전용) |
| fp_align_score 분모 | **`min_len` 으로 변경** (수학적 자연 normalize) | `min_len` + *minimum fingerprint duration* gate | fingerprint score 자체를 *blend 에서 제외* (subtitle 만) |
| blend 의 single-signal path | **AND 의무** (둘 다 신호 있을 때만 분류) | weighted geometric mean (둘 다 양수 일때만 의미) | dual-channel rank-aggregation (score 가 아닌 *순위* 결합) |
| label threshold | **dynamic percentile** (각 run 의 분포 상위 X% 가 high) | hard threshold 재조정 (high=0.92 등) | spec 011 권위 재독 후 *학과 도메인 적합 threshold* 산출 |
| minimum duration | **≥ 5 분** (300 초) | 운영자 설정 가능한 flag | duration 무관 + 짧은 영상 *별도 bucket* 분류 |

권장: A-1=Option A (chunk + max-pool), A-2=Option A (min_len), A-3=Option A
(AND), A-4=Option A (dynamic percentile), A-5=Option A (≥ 5 분). 단 본
권장은 *spec 011 권위 재독* + *운영자 도메인 확인* 후 final 결정.

### Stream B — Confidence 정합 (★ critical)

spec 011 `data-model.md` 의 *분석 enrichment 컬럼* (i2~i8 / suspicion_score
/ grade / reuse_pattern / layer_attribution / baseline_subtracted_*) 모두
NULL — 즉 *최종 confidence 결정* 이 *raw 4-tier 만* 기반. spec 011 권위
의도가 *enrichment 까지 합쳐서 confidence* 라면 *현재 confidence 는 spec
위반*.

Stream B 의 핵심 = **enrichment layer 가 *prerequisite* 이 아니라
*confidence 결정 자체의 입력***. 즉 spec 024 (enrichment) 의 *결과* 가
*spec 023 의 confidence 산출* 에 사용. **두 wave 는 *순차적이 아니라
*상호 의존*** 일 가능성 → spec 011 권위 재독 후 분리/통합 결정.

**가능한 결정 path**:
- (a) **spec 023 = raw 4-tier fix 만**, confidence 는 *현재 raw 기반 유지*
  (단 위 Stream A fix 후 *raw 값 자체가 신뢰* 가능). enrichment 는 spec
  024 에서 *추가 layer*. → spec 011 권위가 *raw 만으로 confidence* 였다면
  정당.
- (b) **spec 023 = raw 4-tier fix + enrichment 의무 layer 까지**, spec
  024 = *advanced 분석* (4-pattern 분류 + Layer A-D defense + 교수
  baseline). → spec 011 권위가 *enrichment 가 confidence 의무 입력* 이면
  정당.
- (c) **spec 023 = end-to-end 재설계**, spec 024 폐기 또는 *style sweep*
  로 격하. → 운영자 시간 + clarification 비용 큼.

권장: spec 011 권위 재독 후 결정. *권위 문서가 (b) 정의* 라면 본 spec 023
의 scope 가 자연스럽게 spec 024 scope 의 일부를 흡수.

### Stream C — 보고서 추적성 (★ critical, *FR-level non-negotiable*, 운영자 명시 의무)

운영자 정확 인용: *"A, B 두 영상이 비슷하다고 했는데 무엇을 근거로 비슷
하다고 하는지 궁금한데"* + *"confidence 가 도출되도록 사용한 모든
parameters 들도 보고서로 제공해 주는 것이 필요합니다. 그래야 사용자가
... 라는 질문에 답할 수 있습니다."*

운영자 결정 (2026-05-23): **본 Stream C 는 spec 023 wave 의 *FR-level
non-negotiable* 의무**. *parameters 노출* 보고서가 *없는* 상태로 spec 023
closure 불가. *Algorithm fix (Stream A) 만 ship 하고 보고서 보강 후속
이양 — 불허*. 즉 Stream A + Stream C 는 *동일 release 묶음 의무*.

#### Stream C 의 FR-level *minimum requirement* (non-negotiable)

본 wave 의 보고서 (HTML + 가능하면 PDF 동반) 는 *페어별 상세 페이지* 안
다음 *모든 parameters* 를 *byte-level 노출* 의무:

##### FR-C-1: 입력 신호의 raw 값 분리 노출
- `tier1_cosine_score` (e5 또는 후속 embedding cosine) + *cosine matrix
  cell 값* (chunk + max-pool 시점)
- `tier1_fp_hamming` (sliding hamming 거리) + `sliding_hamming_best_offset`
  (시간 변환 포함, 예: *A 영상 t=12:34 ↔ B 영상 t=8:21*)
- `subtitle_score` (Jaccard 기반 score, *현재 0 또는 None* 인 경우 *명시*)
- `fingerprint_score` (= 1 − dist / (8 × min_len), spec 023 fix 후)
- *각 score 의 원본 input 길이* (fp_bytes_a, fp_bytes_b, caption_chars_a,
  caption_chars_b, duration_a, duration_b)

##### FR-C-2: blend / threshold / label 의 의사결정 path 노출
- `SUBTITLE_WEIGHT` + `FINGERPRINT_WEIGHT` (현재 0.5/0.5) — *실시간 값
  표시* (운영자 협의 시 변경 가능)
- `blend(subtitle, fingerprint)` 의 *입력 enum* — `(Some, Some)` / `(Some,
  None)` / `(None, Some)` / `(None, None)` 중 어느 path
- `HIGH_CUTOFF` + `MEDIUM_CUTOFF` (현재 0.75/0.60) — *실시간 값 + 본 run
  의 분포 percentile 표시* (dynamic threshold 도입 시 필수)
- `evidence_score` (blend 결과) + *cutoff 와의 차이*
- `confidence` label + *결정 근거 1 줄* (예: *"evidence=0.992 ≥
  HIGH_CUTOFF=0.75 → high"*)

##### FR-C-3: 자막 일치 구간 list 노출
- spec 011 `match_spans` 테이블의 모든 row 노출:
  - `span_index`
  - `start_a_seconds` / `end_a_seconds` (mm:ss 변환 동반)
  - `start_b_seconds` / `end_b_seconds` (mm:ss 변환 동반)
  - `length_seconds`
  - `matched_text_sample` (실제 자막 텍스트, 첫 200 chars)
  - `baseline_subtracted` (0/1)
  - `whitelisted` (0/1)
- *span_info_json = []* 인 페어는 *"자막 일치 구간 0건"* 명시 + *왜 0건
  인지 진단* (예: *"Jaccard segment threshold 0.6 을 넘는 segment 페어
  없음. 즉 자막 데이터는 충분히 다름."*)

##### FR-C-4: 음향 일치 구간 시각화
- chromaprint fingerprint 의 *best_offset* 위치 시간 변환
- *fingerprint 길이* (영상 길이의 어느 비율을 cover 하는지)
- *짧은 fp 경고* — `min(fp_bytes_a, fp_bytes_b) < MIN_FP_BYTES` 시 *"음향
  신호 부족 — 분류 신뢰도 낮음"* 명시 warning

##### FR-C-5: Layer A/B/C/D attribution + baseline 빼기 (spec 024 wave 후 활성)

> 본 항목은 spec 024 enrichment wave 가 *현재 NULL 인 spec 011 컬럼* 을
> 채운 후 자동 활성. 단 spec 023 wave 의 보고서 surface 가 *Layer
> attribution column 자체는 노출 placeholder 적재 의무* (*"미산출
> (spec 024 wave 대기)"* 명시).

- `layer_attribution`: A (공통 어휘) / B (교수 baseline) / C (메타데이터)
  / D (신호 등급) 중 *어느 layer 가 evidence 의 주된 기여* 노출
- `pre_subtraction_i2` vs `i2_cosine_similarity` (baseline 빼기 전/후)
- `pre_subtraction_i6` vs `i6_longest_contiguous_seconds`
- `baseline_subtracted_length_seconds` (총 빼진 길이)

##### FR-C-6: 신뢰도 결정 *자연 언어 narrative* (운영자 facing)

자동 생성 narrative 의 *template* 예시:

> *"이 페어 (A: 정신간호학 6주차 / B: 정신간호학 7주차) 는 자막 segment
> 8건 / 23 초 평균 길이로 일치 (FR-C-3). 음향 지문은 영상 A 의 t=2:13 ~
> t=20:45 구간이 영상 B 의 t=2:08 ~ t=20:38 와 정렬, hamming 거리 0 →
> fingerprint_score = 1.000 (FR-C-4). 두 영상은 같은 교수 (박연경) +
> 같은 학과 (간호학과) → Layer C 증거 강함 (FR-C-5). baseline 빼기 후
> i2 = 0.98 (이전 0.99) → 교수 통상 어휘 제거 후도 신호 유지. evidence
> = 0.999 ≥ HIGH_CUTOFF 0.75 → confidence='high'."*

##### FR-C-7: 운영자 검토 workflow 진입 path
- *false positive 표시* 버튼 → `comparison_results.review_status =
  'FALSE_POSITIVE'`
- *true positive 확인* 버튼 → `review_status = 'CONFIRMED'`
- *spec 011 `phrase_whitelist` 등록* — 자막의 *공통 어휘* 가 신호 driver
  였다면 운영자가 직접 phrase 등록
- *spec 011 `baseline_corpus` seed 등록* — 교수별 baseline phrase
  운영자 등록 path

##### FR-C-8: 보고서 export — CSV / JSON 추적성

본 *parameters 모두* 가 *machine-readable* 형식으로 export 가능 (CSV +
JSON). 운영자 *외부 분석 도구* (Excel / 통계 분석) 입력 호환 의무.

#### Stream C 의 closure 게이트 (FR-C 의무 모두 PASS)

본 wave 의 closure 시점 의무:
- FR-C-1 ~ FR-C-8 모두 *운영자 직접 검증* PASS
- 운영자가 *임의 페어 1 건* 클릭 → *parameters 모두 노출 + narrative
  자연스럽게 읽힘* → *"왜 비슷한가"* 답변 가능
- 운영자 *납득 gate* — 본 보고서 surface 가 *충분* 이라 명시 승인

### Stream D (optional, 권장) — Closure protocol 의무화 (메타)

spec 022 §5 carry-over #12 + F13 sub-requirement + 본 wave 운영자 검증
시점에 발견된 *unit/mock 못 잡은 알고리즘 결함*. 본 spec 023 wave 의
closure 게이트 자체가 다음 의무를 *self-apply*:

1. **운영자 zero-base walkthrough 의무** (실 GPU + 실 archive) — closure
   board 의 `Final` 판정 row 에 *operator quickstart gate PASS* 필수.
2. **Destructive re-run gate** — `--force` 재실행 PASS 의무 (F13 패턴).
3. **운영자 *납득* gate** — 본 wave 의 *알고리즘 fix* 가 *운영자 직접
   검증* 시점에 *전혀 다른 영상 페어가 high evidence* 패턴을 노출
   안 함 의무. 즉 *spec 023 wave 의 closure 게이트* 가 *human-in-loop
   acceptance* 까지 포함.

본 Stream D 가 spec 023 closure 후 closure board template 영구 갱신.
spec 024 / 향후 모든 wave 의 closure 의무.

---

## Goals

### Stream A (P0 critical, *프로젝트 가치 복원*)

1. *운영자 nursing 10 영상* 데이터셋에서 *복붙 페어 1 건만* high evidence
   분류, 나머지 44 페어 모두 *low 또는 medium* 분류. *false positive 0
   목표* (또는 *< 5%*).
2. 2,000+ 영상 scale 에서 *짧은 영상 outlier* 의 *false positive 폭발*
   차단. *minimum duration filter 작동* 검증.
3. embedding cluster collapse 해소 — chunk + max-pool cosine 또는
   *segment-level* 비교 도입. *현실 분포의 시각화* surface 적재 (debug
   tool).

### Stream B (P0 critical, spec 011 권위 정합)

1. spec 011 권위 재독 후 *confidence 결정 공식* 명시. 공식의 *입력* +
   *가중치* + *threshold* 가 운영자 facing 의 *narrative* 와 정합.
2. spec 011 `data-model.md` 의 *score / threshold / Layer defense / baseline
   빼기* 정의가 *현재 구현 vs 권위 의도* 의 어느 쪽이 정확한지 검증.
   *권위* 가 결함 시 *Constitution amendment* 의무.

### Stream C (P0 critical, 운영자 검토 workflow 진입)

1. *페어 상세 페이지* 적재 — 자막 / 음향 / 가중치 / Layer / baseline 모든
   raw evidence + narrative.
2. *운영자 false positive 표시 + phrase_whitelist 등록 + baseline_corpus
   seed* workflow path 적재.

### Stream D (P1 메타, 후속 wave 보호)

1. closure board template 영구 갱신.
2. *Algorithm trust gate* (운영자 직접 검증 + 납득) 의무화.

---

## Non-Goals

- 학과 간 비교 (cross-department reuse) — spec 019 nC2 권위 유지.
- ANN 도입 — spec 019 권위 (전수 nC2 + 신규 incremental).
- Constitution Technology Stack 의 *Rust out-of-scope* 조항 재amendment
  — 본 wave 는 Rust worker *알고리즘 fix* 에 한정 (보조 layer 추가).
- spec 024 의 *enrichment scope* (4-pattern + Layer defense + grade) —
  본 wave 는 *raw 4-tier 신뢰성* + *boundary surface 추적성* 한정 (단
  spec 011 권위 재독 결과 *enrichment 가 confidence 의무* 라면 흡수 가능).

---

## Acceptance signals

### Stream A

- 운영자 nursing 10 영상 데이터셋 *spec 023 fix 후 재실행*:
  - 복붙 페어 (DUPTEST00001 ↔ j4wJbRxcAQA) — high evidence (1.000) 유지
  - 나머지 44 페어 — high 0건 또는 *수동 확인 페어만* high
  - **운영자 *납득* 의무**: HTML 보고서의 *모든* high evidence 페어 가
    *실제로* 재사용 의심 가능
- 2,000+ 영상 scale simulation (or 큰 실 데이터셋) 에서 false positive
  비율 측정.
- 단위 테스트:
  - `fp_align_score(short, long)` 의 *수학적 정의* test (분모 = min_len)
  - `blend((None, Some), …)` 의 *AND* 정책 test
  - chunk + max-pool embedding 의 *영상 별 cluster* test (mean cosine
    가 *학과 단일 영상 vs 다른 학과 영상* 에서 충분히 분리)

### Stream B

- `comparison_results.confidence` 결정 공식이 spec 011 권위와 byte-level
  정합. 권위 mismatch 발견 시 *권위 amendment* 또는 *구현 정렬* path 결정
  적재.
- *각 페어의 confidence 산출 입력 + 가중치 + threshold* 가 보고서에 노출
  (Stream C 와 join).

### Stream C

- HTML 보고서의 *모든* 페어가 *상세 페이지* link.
- 상세 페이지의 *6 evidence surface* (자막 spans / 음향 align / blend
  weights / Layer attribution / baseline 전/후 / narrative) 모두 적재.
- 운영자 *false positive 표시* + *phrase_whitelist 등록* + *baseline
  seed 등록* workflow path 작동.

### Stream D

- `reports/spec023-closure-board.md` 의 Final 판정 table 에 *Algorithm
  trust gate* + *Operator narrative-acceptance gate* row 적재.
- closure board template 갱신.

---

## Out-of-Scope (본 wave 외 — 후속 또는 영구 보류)

- spec 011 의 *5+3 정량 지표 정의 자체* 변경 — 권위 보존. 단 *권위 mismatch*
  발견 시 amendment 작업은 본 wave 안에서 진행 가능.
- *Cross-department* 비교 — 영구 보류 가능.
- ANN 도입 — spec 019 권위.
- spec 024 의 *4-pattern + Layer A-D defense + grade 매핑* 의 *상세 알고리즘
  구현* — 본 wave 는 *raw 4-tier* + *추적성* 한정.
- Stream B (vocab cleanup) — spec 024 흡수.

---

## Related artifacts

- 본 시드: `idea/idea-spec023-reuse-algorithm-trust-and-traceability.md`
- 후속 시드 (enrichment + vocab + closure protocol): `idea/idea-spec024-analysis-enrichment-and-stream-b-cleanup.md`
- spec 011: `specs/011-reuse-fullstack-subtitle/{spec.md,data-model.md,
  plan.md,research.md}`
- spec 019: `specs/019-reuse-rust-worker/{spec.md,contracts/sqlite-schema.md,
  data-model.md}`
- spec 022 closure board: `reports/spec022-closure-board.md`
- spec 022 hand-off v2: `reports/spec022-handoff-20260523-v2.md`
- (TBD, 본 wave 진입 시 작성): `reports/spec022-postclosure-algorithm-defects.md`
  — 본 시드의 *진단 evidence* section 의 standalone 보고서.

---

## Recommended `/speckit.specify` framing

1. **시드 → spec 진입 전 의무 작업**:
   - spec 011 + spec 019 권위 문서 *3 회 재독* (data-model / plan / contracts).
   - 본 시드의 *Stream A 권장 결정 5 항목* 을 운영자 협의 surface 로 확정.
   - *진단 evidence section* 을 별 보고서 (`reports/spec022-postclosure-
     algorithm-defects.md`) 로 분리 적재 — 권위 reference 안정성 확보.
2. **wave 분리 결정**: Stream A+B+C 묶음 vs A 단독 + B/C 후속. 권장:
   *Stream A 단독 0.6.4 PATCH ship* → *Stream B+C 0.7.0 MINOR* 분리. 단
   Stream A 단독으로 *false positive 폭발 차단* 가능. Stream B+C 는
   *추적성 + 권위 정합* 의무.
3. **clarification round 의무 surface** (6 round):
   - Stream A 의 5 결정 (embedding / fp / blend / threshold / duration)
   - Stream B 의 spec 011 권위 mismatch resolution path
   - Stream C 의 보고서 surface 권위 정의
4. **권위 mismatch resolution path** — spec 011 권위 와 현재 구현 사이
   불일치 발견 시 *권위 amendment* (Constitution 의무) 또는 *구현 정렬*
   결정 surface.
5. **운영자 *납득* gate self-apply** — 본 wave 의 closure 게이트가 *운영자
   직접 검증* 의무 (HTML 보고서 운영자가 직접 보고 *납득* 표시).

---

## 본 시드 작성 직후 첫 task (다음 session)

1. **진단 evidence 의 standalone 보고서 분리** —
   `reports/spec022-postclosure-algorithm-defects.md` 작성. 본 시드의
   §"진단 evidence" section + 운영자 nursing 10 영상 데이터셋 + 모든
   numerical proof 보존. spec 023 진입 시 *권위 입력* 으로 사용.
2. **spec 011 + spec 019 권위 재독 round 1** — *score 정의 + threshold +
   blend 약속 + 보고서 surface* 의 *권위 vs 현재 구현* 매트릭스 작성.
3. **Stream A 의 5 결정 운영자 협의** — embedding 단위 / fp 분모 / blend
   policy / threshold / minimum duration 의 final 결정.
4. **`/speckit.specify` 진입** — 본 시드 + standalone 보고서 + 권위 재독
   매트릭스 + 운영자 협의 결과 를 입력으로 spec 023 정식 spec 작성.

## 즉시 가능한 surgical fix (clarification 없이도 진행 가능, 1-3 시간)

> ⚠ 단 *Stream A 의 권장 결정* 이 운영자 협의 후 변경 가능 — 본
> surgical fix 는 *임시 0.6.4 PATCH* 후보. 정식 spec 023 wave 에서
> *재설계* 가능.

- **F-α** (`tier2.rs:319`): `let max_len = a.len().max(b.len());` →
  `let min_len = a.len().min(b.len());` + 분모 = `8 × min_len`
- **F-β** (`tier2.rs:150`): `(None, Some(f)) => f` → `(None, Some(_)) => 0.0`
  (또는 *Medium cap*)
- **F-γ** (tier1 진입 전 pipeline): `if min(duration_a, duration_b) <
  300.0 { continue; }` minimum duration filter
- **F-δ** (`reuse_embed.py:113`): full text → segment-level chunks +
  max-pool cosine matrix

운영자 결정: 본 surgical fix 를 *0.6.4 PATCH* 로 즉시 ship + 정식 spec 023
wave 후속 진행 vs *spec 023 wave 안에서 통합* 진행.
