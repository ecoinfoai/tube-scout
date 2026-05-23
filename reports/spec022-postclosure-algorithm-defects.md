# Spec 022 Post-Closure — Reuse 비교 알고리즘 결함 진단 보고서

- **Date**: 2026-05-23
- **Context**: spec 022 (Production-runtime 안정화 + Stream A) 0.6.3 master
  머지 + tag v0.6.3 직후, 운영자가 `uv run tube-scout reuse analyze
  --department nursing` 실제 결과 직접 검증 시점에 발견된 *알고리즘
  결함* 진단.
- **Authority status**: 본 보고서는 spec 023 wave (Reuse 비교 알고리즘
  신뢰성 + Confidence 정합 + 보고서 추적성 wave) 의 *1차 권위 입력*.
  `idea/idea-spec023-reuse-algorithm-trust-and-traceability.md` 시드의
  *진단 evidence section* 의 standalone 보고서 분리본.
- **Affected wave**: spec 023 (신규, 긴급) — 본 보고서가 정식 spec 진입
  시점 입력. spec 024 (enrichment + Stream B + closure protocol) 는 본
  wave 종결 후 진입 의무.
- **운영자 결정 (2026-05-23)**: Option B — 본 session 종결 + 새 spec 023
  session 에서 정식 wave 진입. surgical fix 는 *spec 023 의 clarification
  round 후* 진행. parameters 노출 보고서 = Stream C 의 *FR-level
  non-negotiable* 의무.

---

## 1. 발견 시점 + 운영자 정직 인용

### 1.1 운영자가 본 실측 결과 (HEAD = `c2389b7`, tag v0.6.3)

```text
$ uv run tube-scout reuse analyze --department nursing --force
  done ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━ 100% • 0:00:00 • 0:00:00
✅ analysis complete | run_id=08369f27-490f-446e-94b7-2e9f6939ae41
   | pairs=45 | high=18 | medium=27 | low=0
   | report=projects/20260523-215950/reuse-department/nursing/index.html

$ uv run tube-scout reuse status --department nursing
[3 runs, 모두 status='success', pairs=45/0, c=0.55/fp=50]
```

### 1.2 운영자 정확 인용 (의심 제기)

> 의심쌍 상위 45건 표에 보면 내가 일부러 2개의 영상을 복사 붙이기 해서
> 제목만 다르게 만든 것(42-2. 박연경 정신간호학 6주차와 7주차)은 확실히
> 같아야 하는 건데, 나머지 쌍은 전혀 다른 교과목 영상인데도 confidence는
> high 이고 evidence score 0.994~0.789 입니다. ... 이것은 자칫, 2천개
> 넘는 영상을 분석한 뒤 완전히 다른 강의영상임에도 수천 개 이상 동일
> 영상이라 의심해야 하는 상황이 발생할 수 있음을 시사하며, 이 프로젝트의
> 가치가 낮아지는 심각한 문제가 될 수 있습니다.

> 방금 가장 evidence score 가 높은 세 개의 영상 (허제은..., 임경민...
> 장준희...) 을 직접 확인했는데 전혀 다른 영상입니다. 임경민... 영상은
> 1분도 채 안되는 영상이고, 음성도 초반에만 잠깐 나오다 보니 실제 음성이
> 없고 화면만 나오는 영상의 경우 문제가 될 수 있겠다 생각은 되지만,
> 전혀 다른 영상임에도 evidence score 가 이렇게 높은 것은 납득이 안
> 됩니다.

> confidence 가 도출되도록 사용한 모든 parameters 들도 보고서로 제공해
> 주는 것이 필요합니다. 그래야 사용자가 "A, B 두 영상이 비슷하다고 했는데
> 무엇을 근거로 비슷하다고 하는지 궁금한데" 라는 질문에 답할 수 있습니다.

운영자 검증 결과 = **45/45 페어 모두 high 또는 low 또는 medium (low=0)**
+ **복붙 페어 외 7 페어가 cosine 0.823~0.855 + evidence 0.985~0.994 +
high** + **납득 불가**.

---

## 2. 단계별 결함 매핑 (운영자 (1)~(7) 분류 정합)

| 단계 | 상태 | 근거 |
|---|---|---|
| (1) Takeout 영상 수집 | ✅ 정상 | spec 016/017/018 적재 — 10 영상 / channel_metadata + video_metadata |
| (2) 자막 추출 | ✅ 정상 | ASR (faster-whisper large-v3 int8_float16). 326 segment / language=ko / source 적재. **자막 데이터 자체는 정확** (Jaccard overlap 측정 시 영상별 단어 set 충분히 다름) |
| (3) 음원 지문 | ✅ 정상 | chromaprint/fpcalc 적재. fp_bytes 1,871 ~ 98,862 = *영상 길이에 비례 정확* |
| (4) DB 적재 + 분석 상태 | ✅ 정상 | spec 011/019/022 (F12/F13 closure) 모두 통과. raw 4-tier 적재 정상 — *적재는 정확하나 값 자체 부정확* |
| **(5) nC2 비교 (페어링 + 입력 신호)** | ⚠ **부분 결함** | nC2 페어링 자체 OK (45=C(10,2)). 단 **비교 입력 신호** 부적절 — embedding source 가 *전체 자막 단일 vector* + *짧은 영상 filter 부재* |
| **(6) 유사도 confidence 산출** | ❌ **심각 결함 (root cause)** | fp_align_score 분모 결함 + blend `(None, Some)` 단일 신호 path + span 없이도 high 분류 |
| **(7) 의심여부 보고서 + 추적성** | ❌ **추적성 결함** | parameters 노출 surface 0 — 운영자 *"왜 비슷한가"* 답변 불가 |

---

## 3. 진단 evidence (numerical proof, 운영자 nursing 10 영상 + `sUJbkkYzNGc` outlier)

### 3.1 운영자 실측 — tier1_cosine_score 분포 (45 페어, 세 번째 run)

```sql
SELECT printf('%.3f', tier1_cosine_score) AS cosine,
       printf('%.3f', tier2_evidence_score) AS evidence,
       confidence,
       tier1_fp_hamming AS fp_dist
FROM comparison_results
WHERE run_id = (SELECT run_id FROM reuse_runs ORDER BY started_at DESC LIMIT 1)
ORDER BY tier1_cosine_score DESC;
```

분포 통계:

| 항목 | 값 |
|---|---|
| `tier1_cosine_score` min | 0.818 |
| `tier1_cosine_score` max | 1.000 |
| `tier1_cosine_score` mean | 0.861 |
| `tier1_cosine_score` median | 0.857 |
| tier1 threshold (default) | 0.55 |
| **tier1 통과율** | **45/45 = 100%** |
| confidence high 페어 수 | 18 |
| confidence medium 페어 수 | 27 |
| confidence low 페어 수 | 0 |

### 3.2 운영자 7 high evidence 페어의 raw 값

```text
A | B | cosine | fp_dist | evidence | confidence
DUPTEST00001 | j4wJbRxcAQA | 1.000 | 0      | 1.000 | high  ← 복붙 페어 (정상)
cNXjxwGGAvs  | sUJbkkYzNGc | 0.854 | 781870 | 0.994 | high  ← 의심
3ZrurYMmUrI  | sUJbkkYzNGc | 0.855 | 440284 | 0.988 | high  ← 의심
sUJbkkYzNGc  | xA2D8Zlnevc | 0.854 | 423025 | 0.988 | high  ← 의심
lemcolIj5Ik  | sUJbkkYzNGc | 0.852 | 392757 | 0.987 | high  ← 의심
sUJbkkYzNGc  | yKA5Hr-gGkM | 0.846 | 387827 | 0.987 | high  ← 의심
DUPTEST00001 | sUJbkkYzNGc | 0.823 | 344005 | 0.985 | high  ← 의심
j4wJbRxcAQA  | sUJbkkYzNGc | 0.823 | 344005 | 0.985 | high  ← 의심
```

→ **7 의심 페어 모두 `sUJbkkYzNGc` 와 paired**. 즉 *한 outlier 영상* 이
*전체 영상* 의 7 페어 모두를 high evidence 로 끌어올림.

### 3.3 `sUJbkkYzNGc` 의 fingerprint + caption 통계

```sql
SELECT video_id, length(fingerprint) AS fp_bytes, duration
FROM audio_fingerprint ORDER BY fp_bytes;
```

| video_id | fp_bytes | duration (초) |
|---|---|---|
| **`sUJbkkYzNGc`** | **1,871** | **105.0** |
| `f1AcdYPKBV0` | 41,899 | 1,301.0 |
| `_oYUS7rC2w0` | 42,928 | 1,309.0 |
| `j4wJbRxcAQA` | 44,119 | 1,321.0 |
| `DUPTEST00001` | 44,119 | 1,321.0 |
| `yKA5Hr-gGkM` | 49,603 | 1,508.0 |
| `lemcolIj5Ik` | 50,224 | 1,573.0 |
| `xA2D8Zlnevc` | 54,012 | 1,677.0 |
| `3ZrurYMmUrI` | 56,155 | 2,132.0 |
| `cNXjxwGGAvs` | 98,862 | 2,948.0 |

`sUJbkkYzNGc` caption (전체 312 chars, 9 segments):
```
"네 8주차이고 여러분들이 연구 세미나가 진도가 지금 다 나간 상황이기
때문에 제가 시험때 안내한 것처럼 여러분들이 1주차 때 했던 내용을
그대로 저희가 올리기로 했습니다. 그래서 그제 참조하시고 여러분 준비해
주시면 되고 우리가 다다음주에 대면으로 우리가 발표를 할 예정이니까..."
```

→ *과제 안내성 짧은 영상* (강의 영상 아님). duration = 105 초, fingerprint
= 1,871 byte (다른 영상의 ~3%).

### 3.4 caption Jaccard overlap — *영상별 단어 자체는 충분히 다름*

첫 1500 chars (e5 embedding 입력 영역) 의 *단순 한국어 단어 set Jaccard*:

| 페어 | Jaccard | 공통 단어 / 합집합 |
|---|---|---|
| `3ZrurYMmUrI` vs `cNXjxwGGAvs` | 0.058 | 30 / 515 |
| `3ZrurYMmUrI` vs `f1AcdYPKBV0` | 0.048 | 26 / 545 |
| `3ZrurYMmUrI` vs `_oYUS7rC2w0` | 0.044 | 16 / 365 |
| `DUPTEST00001` vs `cNXjxwGGAvs` | 0.027 | 14 / 523 |
| `DUPTEST00001` vs `_oYUS7rC2w0` | 0.016 | 6 / 367 |
| `_oYUS7rC2w0` vs `j4wJbRxcAQA` | 0.016 | 6 / 367 |
| **`DUPTEST00001` vs `j4wJbRxcAQA`** (복붙) | **1.000** | **258 / 258** |

→ 복붙 페어 외 모든 페어가 Jaccard ≤ 0.058. **자막 자체는 충분히 다름**.
즉 e5-large 가 *의미적 차별화* 를 못하는 것 (cluster collapse) 이지
자막 데이터의 결함이 아님.

---

## 4. 5 결함 진단 (algorithm-level, 본 wave 의 권위)

### 결함 A-1 — Embedding source 의 단일 vector + truncate (cluster collapse)

**위치**: `src/tube_scout/services/reuse_embed.py:113,175-180`

**코드**:
```python
full = " ".join(parts)              # 326 segment → 단일 string
# ... 그 후
prefixed = [f"passage: {text}" for _, text in items]  # e5 prefix
encoder = _load_encoder(model_name)  # intfloat/multilingual-e5-large
raw = encoder.encode(
    prefixed,
    normalize_embeddings=True,
    batch_size=8,
    show_progress_bar=False,
)
```

**결함**:
- e5-large max input = 512 token (≈ 1,500 chars).
- 영상 자막 길이 = 11,000 ~ 19,000 chars → **80~92% truncate**.
- 첫 1,500 chars 자체는 영상별 다름 (Jaccard 0.016~0.058) 단 e5-large 가
  *한국어 학과 강의 도메인* 에서 *의미적 차별화* 실패 → cluster collapse.
- 결과: 45/45 페어 cosine ≥ 0.818, mean 0.861.

**Numerical proof**: tier1 threshold 0.55 → 통과율 100% → tier1 filter
역할 부재.

### 결함 A-2 — `fingerprint_align_score` 분모 정의 결함 (★ critical, 본 문제의 root cause)

**위치**: `rust/crates/tube-scout-reuse/src/tier2.rs:317-326`

**코드**:
```rust
fn fingerprint_align_score(a: &[u8], b: &[u8]) -> f64 {
    let max_len = a.len().max(b.len());       // ← *긴* 쪽 분모
    let dist = sliding_hamming(a, b) as f64;   // ← *짧은* 쪽만 비트 비교
    let max_bits = (8 * max_len) as f64;
    (1.0 - dist / max_bits).clamp(0.0, 1.0)
}
```

**결함**:
- `sliding_hamming(a, b)` 최대 출력 = `8 × min_len`.
- 분모 = `8 × max_len`.
- `score = 1 − dist/max_bits ≥ 1 − min_len/max_len`.
- 짧은 fingerprint 와 긴 fingerprint 비교 시 score 가 *수학적으로 inflate*.

**Numerical proof** (`sUJbkkYzNGc` vs `3ZrurYMmUrI`):
- `dist` 최대 = 8 × 1,871 = 14,968 bits
- `max_bits` = 8 × 56,155 = 449,240 bits
- `score 상한` = 1 − 14968/449240 = **0.967**
- 의미: *완전히 무작위 비트 차이* 여도 score ≥ 0.967.

→ 운영자 7 의심 페어 모두 본 결함으로 *수학적으로 설명됨*.

### 결함 A-3 — `blend((None, Some))` single-signal path

**위치**: `rust/crates/tube-scout-reuse/src/tier2.rs:147-153`

**코드**:
```rust
fn blend(subtitle: Option<f64>, fingerprint: Option<f64>) -> f64 {
    match (subtitle, fingerprint) {
        (Some(s), Some(f)) => SUBTITLE_WEIGHT * s + FINGERPRINT_WEIGHT * f,
        (Some(s), None) => s,
        (None, Some(f)) => f,                  // ← fp 단일 통과
        (None, None) => 0.0,
    }
}
```

**결함**:
- 운영자 7 의심 페어 모두 `span_info_json = []`. subtitle_score_and_spans
  가 *spans 없음* + *score 0 (또는 None)* 반환.
- `(None, Some(fp))` path → evidence = fp_score *단일 신호 만으로 high*.
- *자막 신호가 충분히 다르다는 정보* 가 blend 에 입력 안 됨.

**Numerical proof**: 운영자 7 페어 모두 fp_score 결함 (A-2) + single-signal
path (A-3) 결합 → evidence 0.985~0.994 → confidence='high'.

### 결함 A-4 — HIGH_CUTOFF + tier1 threshold 가 현실 분포에 부적합

**위치**:
- `rust/crates/tube-scout-reuse/src/tier2.rs:84-88`:
  ```rust
  const HIGH_CUTOFF: f64 = 0.75;
  const MEDIUM_CUTOFF: f64 = 0.60;
  ```
- `cli/reuse.py` default tier1 threshold = `c=0.55`

**결함**:
- e5 + fp inflation 현실 분포에서 *모든 페어* 가 evidence ≥ 0.6 → low=0
  결과.
- *분류기 의미 0* — *임의 페어가 모두 의심 대상*.

### 결함 A-5 — 짧은 영상 minimum duration filter 부재

**위치**: tier1 진입 전 pipeline (`cli/reuse.py` 또는 Rust worker 내부)

**결함**:
- `sUJbkkYzNGc` (105 초, 312 chars caption, 1,871 byte fp) = *과제 안내
  영상*. 강의 영상 아님.
- 현재 pipeline 은 *모든 영상* nC2 페어링 → outlier 가 *모든 영상* 과 paired.

**Numerical proof**: 운영자 7 high evidence 페어 중 7 페어 모두 outlier
paired.

### 결함 A-6 — span 없이 confidence='high' 분류 (spec 011 권위 위배 의심)

**위치**: `rust/crates/tube-scout-reuse/src/tier2.rs:120-125` + spec 011
data-model.md `match_spans` 정의

**결함**:
- `span_info_json = []` 인 페어 7 건 모두 `confidence = 'high'`.
- spec 011 `data-model.md` 의 `match_spans` entity = *재사용 영역의 위치
  evidence*.
- span 없이 *high* 는 spec 011 권위 위배 의심.

**Resolution path 의무**: spec 011 권위 재독 후 *권위 amendment* vs
*구현 정렬* 결정.

### 결함 A-7 — 보고서 추적성 부재 (운영자 명시 지적)

**위치**: `src/tube_scout/reporting/` 또는 `reuse_report.py`

**결함** (운영자 정확 인용):
- *자막 어느 segment 가 일치?* — span_info_json=[] + 보고서 노출 안 함
- *음향 어느 구간이 일치?* — sliding_hamming best_offset 적재 안 됨
- *blend 의 subtitle/fingerprint weight + 각 raw 값?* — 보고서 노출 안 함
- *Layer A/B/C/D attribution* — spec 011 enrichment NULL → 노출 안 함
- *baseline 빼기 전/후* — 동일

→ 운영자 *"왜 비슷한가"* 답변 surface 0.

---

## 5. 2,000+ 영상 scale 의 false positive 추정 (운영자 우려의 mathematical foundation)

**가정**: 운영자 분포 (`sUJbkkYzNGc` 같은 *짧은 영상 1 개* 가 *전체* 와
high evidence) 를 N=2,000 으로 확장.

| 짧은 영상 수 K | 전체 페어 nC2 = C(2000, 2) | high evidence false positive 예상 |
|---|---|---|
| 0 | 1,999,000 | 0 (정상) |
| 1 | 1,999,000 | ~1,999 (outlier 1 개 × (N−1) 페어) |
| 5 | 1,999,000 | ~9,985 (outlier × (N−K)) |
| 20 | 1,999,000 | ~39,800 (outlier × (N−K)) |
| 100 | 1,999,000 | ~190,000 (outlier × (N−K) + outlier 간 페어) |

운영자 우려 (*수천 개 이상 false positive*) = **현재 알고리즘 + 학과 내
짧은 영상 5~20 개 + 본 5 결함 = 수학적으로 보장**.

프로젝트 가치 (학과 강의 재사용 탐지) 의 *핵심 deliverable* (분류기
신뢰성) 가 **현재 0 에 가까움**.

---

## 6. spec 023 wave 의 Surgical Fix 후보 (clarification 없이도 진행 가능, 1-3 시간)

> ⚠ 본 surgical fix 는 *spec 023 의 clarification round 후* 진행 권장.
> 운영자 결정 (2026-05-23): *spec 023 wave 안에서 통합 진행* (임시
> 0.6.4 PATCH ship 안 함).

### F-α (결함 A-2 fix, ★ 가장 critical)

**파일**: `rust/crates/tube-scout-reuse/src/tier2.rs:319`

**변경**:
```rust
- let max_len = a.len().max(b.len());
+ let min_len = a.len().min(b.len());
  let dist = sliding_hamming(a, b) as f64;
- let max_bits = (8 * max_len) as f64;
+ let max_bits = (8 * min_len) as f64;
  (1.0 - dist / max_bits).clamp(0.0, 1.0)
```

**효과**: 짧은 fingerprint inflation 즉시 차단. 운영자 7 의심 페어
evidence 가 *실제 분포* 로 떨어짐.

**단위 테스트 필요**: identical fp = 1.0, opposite-bit fp of *equal length*
≈ 0.0, *short vs long disjoint fp* 의 *기대 score 분포* 검증.

### F-β (결함 A-3 fix)

**파일**: `rust/crates/tube-scout-reuse/src/tier2.rs:150`

**변경**:
```rust
- (None, Some(f)) => f,
+ (None, Some(_)) => 0.0,  // single-signal: subtitle 없으면 confidence 부여 거부
- (Some(s), None) => s,
+ (Some(_), None) => 0.0,  // 동일 — fp 없으면 confidence 부여 거부
```

또는 **medium cap** (둘 다 가지면 더 강한 신호 — *gating* 의무):
```rust
(None, Some(_)) | (Some(_), None) => MEDIUM_CUTOFF * 0.99,  // medium 까지만
```

권장: 운영자 협의 후 결정.

### F-γ (결함 A-5 fix)

**파일**: tier1 진입 전 pipeline (가능 위치: `cli/reuse.py` 또는 Rust
worker)

**변경**:
```python
# 페어링 단계 진입 전:
MIN_DURATION_SEC = 300  # 5 분
videos = [v for v in videos if v.duration >= MIN_DURATION_SEC]
# 또는 *별도 bucket* 분류 + 보고서 명시
```

권장: *minimum_duration* 운영자 설정 가능 flag (`--min-duration 300`).

### F-δ (결함 A-1 fix, 가장 work-heavy)

**파일**: `src/tube_scout/services/reuse_embed.py:90-180`

**변경**:
- `_read_transcripts` 가 *전체 텍스트* 가 아닌 *chunk list* 반환 (overlap-stride
  256 token chunks 기본)
- `build_embeddings` 가 *영상별 multi-vector* parquet 적재
- Rust worker tier1 cosine 계산이 *chunk vs chunk max-pool* 로 변경

권장: spec 023 정식 wave 의 *main work* (1-2 일 분량).

---

## 7. 운영자 결정 surface (spec 023 wave 진입 시점)

| 결정 | Option | 운영자 권한 |
|---|---|---|
| spec 023 wave 분리 | Stream A 단독 vs Stream A+B+C 묶음 | `/speckit.specify` |
| F-α/β/γ/δ ship | 정식 spec 023 wave 안에서 통합 (확정, 2026-05-23) | (확정) |
| embedding 단위 (A-1 fix) | chunk + max-pool / segment-level / 다른 모델 | `/speckit.clarify` |
| fp_align_score 분모 (A-2 fix) | `min_len` / `min_len + minimum duration gate` / fp 제외 | `/speckit.clarify` |
| blend single-signal (A-3 fix) | AND 의무 / weighted geometric mean / rank-aggregation | `/speckit.clarify` |
| label threshold (A-4 fix) | dynamic percentile / hard threshold 재조정 / 권위 재독 | `/speckit.clarify` |
| minimum duration (A-5 fix) | ≥ 5 분 / 운영자 flag / duration 무관 + 별도 bucket | `/speckit.clarify` |

---

## 8. 본 보고서의 권위 위치

- 본 보고서는 **spec 023 wave 의 1차 권위 입력**. `/speckit.specify` 단계
  진입 시 본 보고서 전체를 *입력* 으로 사용 의무.
- 본 보고서의 *진단 evidence section* 은 spec 023 시드
  (`idea/idea-spec023-reuse-algorithm-trust-and-traceability.md`) 와 *byte-level
  정합*. 시드는 *meta + scope*, 본 보고서는 *evidence + numerical proof*.
- 본 보고서 작성 시점 이후의 *추가 발견* 은 본 보고서에 *append* 의무
  (별 파일 분기 금지) — 권위 single source-of-truth 보존.

---

## 9. 다음 session 진입 시점 의무 작업

1. **spec 011 + spec 019 권위 재독** (data-model / plan / contracts / research).
   *score 정의 + threshold + blend 약속 + 보고서 surface* 의 *권위 vs 현재
   구현* 매트릭스 작성.
2. **본 보고서 § 7 의 5 결정 운영자 협의**.
3. **`/speckit.specify` 진입** — 본 보고서 + spec 023 시드 + 권위 재독
   매트릭스 + 운영자 협의 결과 를 입력으로 spec 023 정식 spec 작성.
