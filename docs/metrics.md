# tube-scout 영상 메트릭 전수 카탈로그

> 작성 2026-05-24 — spec 023 closure(HEAD `05d2c16`) 기준.
> 영상(Takeout mp4) → ASR 자막 + chromaprint 음성지문 + Takeout 메타데이터
> 위에서 산출되는 **모든 메트릭 45종**을 한 표로 정리한다.
> 권위: `specs/011-reuse-fullstack-subtitle/data-model.md`,
> `specs/019-reuse-rust-worker/data-model.md`,
> `specs/023-reuse-algorithm-trust/`, `reports/spec023-authority-reconciliation.md`.

## 범례

- **출처**
  - `자막` — ASR(faster-whisper) JSON 또는 e5-large 임베딩
  - `지문` — chromaprint(fpcalc) BLOB
  - `메타` — Google Takeout CSV 적재
  - `종합` — 위 셋 중 둘 이상의 결합
  - `품질` — 자막/메타 위에서 산출되는 QC 플래그
- **상태**
  - `채움` — 현재 실제로 계산되어 DB/JSON 에 적재됨
  - `NULL placeholder` — 컬럼은 있으나 값이 비어 있음 (spec 024 인계 대기)
  - `내부` — 계산은 되지만 별도 컬럼으로 저장되지 않고 blend 결과만 남음
- **권위 위치 단축**
  - `cr.*` = `comparison_results` 컬럼
  - `vm.*` = `video_metadata` 컬럼
  - `af.*` = `audio_fingerprint` 컬럼
  - `qr.*` = `quality_results` 컬럼
  - `rr.*` = `reuse_runs` 컬럼

---

## 1. 자막(Caption / Embedding) 기반

| 연번 | 메트릭명 | 출처 | 특징 | 산출 방법 | 활용 방법 | 비고 |
|---|---|---|---|---|---|---|
| 1 | `i2_cosine_similarity` (= `cr.tier1_cosine_score`) | 자막 | REAL [0.0, 1.0] | 두 영상의 e5-large chunk 임베딩(window=256, stride=128) **max-pool cosine** (spec 023 R-1) | Tier 1 후보 컬링(`cosine_threshold` 이상 통과), `suspicion_score` 가중치 i2 입력 | 채움. 모델 `intfloat/multilingual-e5-large` 1024-dim. `services/reuse_embed.py`, `rust/.../tier1.rs` |
| 2 | `cr.i1_hash_match` | 자막 | INT 0/1 | SHA256 자막 텍스트 완전일치 | 완전동일 자막 검출 (spec 007 호환만) | spec 019 이후 i2 가 대체. 비활성에 가까움 |
| 3 | `cr.i3_change_rate` | 자막 | REAL [0.0, 1.0] | `(A_words △ B_words) / (A_words ∪ B_words)` 워드-셋 자카르 거리 | 수정/편집 강도 측정. `suspicion_score` 가중치 (낮을수록 의심↑) | 채움. `services/content_comparator.py:33` |
| 4 | `cr.i4_new_term_count` | 자막 | INT (≥0) | `len(B_words − A_words)` set 차집합 | 신규 용어 삽입량. `suspicion_score` 가중치 | 채움. `services/content_comparator.py:64` |
| 5 | `cr.i5_duration_diff_seconds` | 자막+메타 | REAL (초) | `|duration_a − duration_b|` | 길이 차이 sanity. `suspicion_score` 가중치 | 채움. `services/content_comparator.py:79` |
| 6 | `cr.i6_longest_contiguous_seconds` | 자막(span) | REAL (초) | `match_spans` 중 `max(end_a − start_a)` | "통째 vs 산발" 패턴 분류(ratio = i6/min(duration) ≥ 0.50), `suspicion_score` i6 | **NULL placeholder** — spec 024 의무. `services/match_metrics.py:16` |
| 7 | `cr.i7_distribution_dispersion` | 자막(span) | REAL [0.0, 1.0] | match_span 길이를 10개 시간축 bucket 으로 나누어 `1 − stddev/mean` | 일치 구간이 균등 분포(1) vs 한곳 집중(0) 측정. `suspicion_score` i7 | **NULL placeholder** — spec 024 의무. `services/match_metrics.py:34` |
| 8 | `cr.i8_position_diversity` | 자막(span) | REAL {0, 0.333, 0.667, 1.0} | match_span midpoint 를 early/middle/late 3-bin 으로 묶고 `covered_thirds / 3` | 타임라인 위 위치 다양성. `suspicion_score` i8 | **NULL placeholder** — spec 024 의무. `services/match_metrics.py:79` |
| 9 | `subtitle_score` (tier2 내부 신호) | 자막 | REAL [0.0, 1.0] | Jaccard segment matching(0.6 threshold) → 최장 연속 일치 토큰 수 / min(total_tokens) | `tier2_evidence_score` 의 50% blend 입력 | 내부. Rust `tier2.rs:subtitle_score_and_spans()` |

## 2. 음성지문(Audio Fingerprint) 기반

| 연번 | 메트릭명 | 출처 | 특징 | 산출 방법 | 활용 방법 | 비고 |
|---|---|---|---|---|---|---|
| 10 | `af.fingerprint` | 지문 | BLOB (chromaprint base64 decode) | `fpcalc` 가 영상 음원에서 추출한 음향 hash 시퀀스 | tier1/tier2 fp 신호의 원천 데이터 | 채움. `services/audio_fingerprint.py:78` |
| 11 | `af.extracted_at` | 지문 | TEXT ISO-8601 | 추출 시각 | 재처리 판정 (audio_fp 갱신 여부) | 채움 |
| 12 | `cr.audio_fp_hamming` (= `cr.tier1_fp_hamming`) | 지문 | INT (≥0) | sliding-window XOR popcount, 짧은 fp 가 긴 fp 위를 슬라이드해 최소 hamming | Tier 1 컬링 (`fp_distance_threshold` 이하 통과) | 채움 (spec 019 v5+). Rust `tier1` |
| 13 | `fp_align_score` (tier2 내부 신호) | 지문 | REAL [0.0, 1.0] | `1.0 − min_hamming / (8 × min_len)` (spec 023 R-4 분모 `min_len`) | `tier2_evidence_score` 의 50% blend 입력 | 내부. Rust `tier2.rs:fingerprint_align_score()` |

## 3. 동영상 메타데이터(Takeout) 기반

| 연번 | 메트릭명 | 출처 | 특징 | 산출 방법 | 활용 방법 | 비고 |
|---|---|---|---|---|---|---|
| 14 | `vm.duration_seconds` | 메타 | REAL (초) | Takeout CSV `근사치 길이(밀리초)` / 1000 | i5 정규화, Q-002(5분 미만 컷), spec 023 R-5 short-duration 페어 skip | 채움 |
| 15 | `vm.published_at` (그리고 `vm.created_at`) | 메타 | TEXT ISO-8601 | Takeout CSV `동영상 생성 타임스탬프` | 영상 순서·주차 추론, 동일 주차/다른 주차 reuse_pattern 분기 | 채움 |
| 16 | `vm.title` | 메타 | TEXT (원본 제목) | Takeout CSV `동영상 제목(원본)` | 리포트 표시, parsed_titles 입력 (교수/주차 추출) | 채움 |
| 17 | `vm.youtube_channel_id` (구 `channel_id`) | 메타 | TEXT (FK → `channel_metadata`) | Takeout CSV `채널 ID` | 채널/학과 그룹화, 교수 풀 매핑 | 채움. spec 024 에서 `channel_id` → `youtube_channel_id` 리네임 |
| 18 | `vm.privacy_status` | 메타 | TEXT enum {`public`, `unlisted`, `private`} | Takeout CSV `개인 정보 보호` → `_PRIVACY_MAPPING` 정규화 | 공개/비공개 필터 | 채움. `services/takeout_ingest.py:62` |
| 19 | `vm.language` | 메타+ASR | TEXT (ISO-639) | ASR 결과 또는 Takeout 메타에서 추론 | 모델 선택, 다국어 자막 처리 | 채움 |
| 20 | `week_number` (파생) | 메타 파생 | INT 1~16 | parsed_titles 정규식으로 제목에서 추출 | reuse_pattern 의 "same-week vs different-week" 분기 | NULL placeholder — spec 025 대기. v9 view 컬럼 |
| 21 | `professor_name` (파생) | 메타 파생 | TEXT | parsed_titles 또는 professor_pool 매칭 | 교수별 reuse 격리, M-nC2 모드 입력 | NULL placeholder — spec 025 대기 |

## 4. 종합 / Tier 2 / Layer / 정책

| 연번 | 메트릭명 | 출처 | 특징 | 산출 방법 | 활용 방법 | 비고 |
|---|---|---|---|---|---|---|
| 22 | `cr.tier1_cosine_score` | 종합 | REAL [0.0, 1.0] | (= 항목 1) | Tier 1 페어 컬링, confidence 입력 | 채움 |
| 23 | `cr.tier1_fp_hamming` | 종합 | INT | (= 항목 12) | Tier 1 페어 컬링, confidence 입력 | 채움 |
| 24 | `cr.tier2_evidence_score` | 종합 | REAL [0.0, 1.0] | `0.5 × subtitle_score + 0.5 × fp_align_score`. spec 023 R-5 **AND 정책**: 한 신호만 존재 → 0.0 강등, 모든 신호 부재 → NULL | confidence 라벨 결정의 직접 입력 | 채움. Rust `tier2.rs:blend()` |
| 25 | `cr.confidence` | 종합 | TEXT enum {`high`, `medium`, `low`, NULL} | tier2 score bucketing: ≥0.75→high, ≥0.60→medium, <0.60→low, NULL→NULL. spec 023 R-4 는 percentile 동적 라벨 적용 가능 | operator 정렬, 리포트 우선순위 | 채움 |
| 26 | `cr.suspicion_score` | 종합 | REAL [0, 100] 또는 NULL | i1~i8 정규화 후 `Σ weight_k × norm_k` (spec 011 권위, weights ∈ policy.yaml). Layer A excluded → NULL | grade 산정의 직접 입력 | **NULL placeholder** — spec 024 의무. `services/reuse_scoring.py:66` |
| 27 | `cr.grade` | 종합 | TEXT enum {`critical`, `high`, `moderate`, `normal`, NULL} | suspicion_score bucketing + Layer C demote(한 단계↓) + Layer A excluded→NULL | UI 색상 코딩, 리포트 우선순위 | **NULL placeholder** — spec 024 의무. `services/reuse_scoring.py:131` |
| 28 | `cr.reuse_pattern` | 종합 | TEXT enum {`whole-same-week`, `scattered-same-week`, `whole-different-week`, `scattered-different-week`, NULL} | i6 비율(≥0.50→whole) × 주차 동일여부 교차곱, i7 분산을 tie-break | 재생산(whole) vs 편집(scattered) 분류 | **NULL placeholder** — spec 024 의무. `services/pattern_classifier.py` |
| 29 | `cr.layer_attribution` | 종합 | TEXT (JSON list) | `[{"layer":"A","action":"excluded","reason":"contiguous<60s"}, ...]` 형태로 Layer A/B/C/D 적용 trace 누적 | operator audit, 컴플라이언스 추적 | **NULL placeholder** — spec 024 의무. `services/layer_defense.py` |
| 30 | `cr.baseline_subtracted_length_seconds` | 종합 | REAL (초) | `baseline_corpus` 의 공통구문(인사말/공지) 을 match_spans 에서 차감한 길이 | Layer B 효과 측정, pre_subtraction_* 와 대비 | **NULL placeholder** — spec 024 의무 |
| 31 | `cr.pre_subtraction_i2` | 종합 | REAL | baseline 차감 *전* 의 i2 값 | Layer B before/after audit | **NULL placeholder** — spec 024 의무 |
| 32 | `cr.pre_subtraction_i6` | 종합 | REAL | baseline 차감 *전* 의 i6 값 | Layer B before/after audit | **NULL placeholder** — spec 024 의무 |
| 33 | `cr.review_status` | 종합(운영자 입력) | TEXT enum {`UNREVIEWED`, `PENDING`, `CONFIRMED_DUPLICATE`, `FALSE_POSITIVE`} | operator 수동 검토 (web UI 또는 CLI) | Layer D 가 FALSE_POSITIVE 페어를 다음 run 에서 skip/demote | 채움. spec 011/023 권위 |
| 34 | `cr.evaluated_at` | 종합(메타) | TEXT ISO-8601 | Rust tier2 평가 완료 시각 | 분석 시점 추적 | 채움 |
| 35 | `cr.run_id` | 종합(메타) | TEXT (UUID v4 FK → `reuse_runs`) | orchestrator 생성, worker 가 페어마다 INSERT | run 회차 추적, checkpoint/resume, 다중 run 페어 격리 | 채움. spec 019/022 v6 권위 |
| 36 | `match_spans` 테이블 (cf. `cr.span_info_json` 과도기 캐시) | 종합 | 정규화 테이블: `(comparison_id FK, start_a_seconds, end_a_seconds, start_b_seconds, end_b_seconds, span_text_a, span_text_b, confidence_per_span)` | Rust tier2 `subtitle_score_and_spans()` 결과를 INSERT (spec 023 v7 활성) | side-by-side 영상 검토, 타임라인 시각화, i6/i7/i8 산출의 원천 | 채움 (v7+). `span_info_json` 은 cleanup 예정 |
| 37 | `cr.matching_mode` | 종합(설정) | TEXT enum {`M-default`, `M-nC2`} | CLI 인자 또는 orchestrator 결정 | 모든 페어 vs 교수 풀 nC2 분기 | 채움 |
| 38 | `cr.professor_id` | 종합(설정) | TEXT (FK → `professor_pool`) | professor_pool_membership 참조 | M-nC2 모드에서 교수별 분석 격리 | 채움 (M-nC2 페어만) |
| 39 | `rr.cosine_threshold` / `rr.fp_distance_threshold` | 종합(정책) | REAL / INT | CLI 인자 또는 `policy.yaml` 기본값 | Tier 1 컬링 기준 (run 별 기록) | 채움 |
| 40 | `rr.threshold_distribution_json` | 종합(정책 메타) | TEXT (JSON, `ThresholdDistribution` 모델) | spec 023 R-4 dynamic percentile 산출(`finalize_run_meta`) — high/medium/low percentile + `pairs_skipped_short_duration` | dynamic threshold 조정의 근거 | 일부 채움 (spec 023 v7 추가). |
| 41 | `policy.yaml` (또는 `policy_config` 테이블) | 종합(프로젝트 정책) | YAML/JSON | admin 등록 또는 bootstrap. 키: `layer_a_min_seconds`, `layer_c_evolution_band`, `matching_cosine_cull`, `pattern_whole_threshold_ratio`, `suspicion_score_weights{i1..i8}`(합=1.0), `grade_thresholds{critical,high,moderate}`, `blend_weights{subtitle,fingerprint}` | 모든 layer/grade/pattern/blend 계산의 중앙 정책 | 일부 채움 (Option B 선택). 세부 설계 spec 024 중 |

## 5. 품질(QC) 메트릭

| 연번 | 메트릭명 | 출처 | 특징 | 산출 방법 | 활용 방법 | 비고 |
|---|---|---|---|---|---|---|
| 42 | `qr.q001_voice_present` | 품질 | INT 0/1 | `len(segments) > 0` | 음성 없음 영상 컬링 | 채움. `services/quality_checker.py:76` |
| 43 | `qr.q002_min_duration` | 품질 | INT 0/1 | `duration_seconds ≥ 300` (5분) | 너무 짧은 영상 컬링 | 채움. `services/quality_checker.py:87` |
| 44 | `qr.q003_course_relevance` / `qr.q004_silence_ratio` / `qr.q005_speech_density` | 품질 | REAL [0.0, 1.0] / REAL / REAL (chars/min) | 자막 segment 분석 (학과 키워드 매칭, 침묵 비율, 분당 음성 밀도) | 학과 과정 연관성·침묵·밀도 컷오프 | 채움 |
| 45 | `processing_status.caption_source` (≈ `asr_quality_flags`) | 품질/메타 | TEXT enum {`youtube_official`, `local_asr`, `fallback`} | caption 취득 경로 기록 | 자막 신뢰성 판정, audit trail | 채움. `services/takeout_ingest.py` |

---

## 부록 A. 임베딩 Parquet 스키마(메트릭 1·22 의 원천)

`data/<alias>/02_analyze/reuse/embeddings.parquet` — spec 023 R-1 chunked 스키마:

| 컬럼 | 타입 | 설명 |
|---|---|---|
| `video_id` | Utf8 | 영상 식별자 (YouTube ID) |
| `chunk_index` | Int32 | 한 영상 내 chunk 순번 (0..N-1) |
| `department` | Utf8 | 학과 alias |
| `chunk_start_token` | Int32 | 자막 토큰열 내 시작 인덱스 |
| `chunk_end_token` | Int32 | 자막 토큰열 내 종료 인덱스 |
| `vector` | List<Float32> (1024-dim) | e5-large 인코더 출력 |

영상 1편이 여러 row (chunk 수만큼) 를 가지며, Rust `tube-scout-reuse` 가 `ChunkedEmbeddings` 로 로드해 GEMM cosine 을 계산한다.

## 부록 B. spec 024 인계 항목 (NULL placeholder 메트릭 8 종)

| 메트릭 | 권위 정의 | spec 024 의무 |
|---|---|---|
| `i6_longest_contiguous_seconds` | match_spans 최장 span 길이 | match_spans 기반 산출 + UPSERT |
| `i7_distribution_dispersion` | match_spans 길이 시간축 10-bucket stddev | 동일 |
| `i8_position_diversity` | match_spans midpoint 3-bin 다양성 | 동일 |
| `reuse_pattern` | 4-pattern 분류 | i6 ratio + week flag + i7 tie-break |
| `layer_attribution` | Layer A/B/C/D trace JSON | algorithm-time 에 생성 + UPSERT |
| `baseline_subtracted_length_seconds` | Layer B 차감분 | baseline_corpus matching → span 차감 |
| `suspicion_score` | i1~i8 정규화 weighted sum | policy.yaml weights 로 계산 |
| `grade` | suspicion_score bucketing + Layer C demote | spec 011 권위 매핑 |

세부 인계 명세: `reports/spec023-authority-reconciliation.md`.

## 부록 C. 데이터 흐름 한눈 보기

```
Takeout mp4
   ├──→ Takeout CSV ─────────────────→ vm.* (메타 14~20)
   ├──→ ffmpeg/fpcalc ──→ af.fingerprint (10~13)
   └──→ ASR (faster-whisper int8) ──→ transcripts/<vid>.json
                                          ├──→ e5-large embed ──→ embeddings.parquet ──→ tier1 cosine (1)
                                          ├──→ content_comparator ──→ i3·i4 (3·4)
                                          ├──→ quality_checker ──→ qr.* (42~45)
                                          └──→ tier2 subtitle_score_and_spans ──→ match_spans (36) ──→ i6·i7·i8 (6~8)

Rust worker
   ├──→ tier1 컬링 (cosine + fp hamming)         ──→ cr.tier1_*
   └──→ tier2 blend (subtitle + fp_align, AND)   ──→ cr.tier2_evidence_score, cr.confidence

Python 후처리 (spec 024 예정)
   ├──→ Layer A/B/C/D defense                    ──→ cr.layer_attribution + baseline_subtracted_*
   ├──→ suspicion_score (policy.yaml weights)    ──→ cr.suspicion_score
   ├──→ grade bucketing                          ──→ cr.grade
   └──→ pattern classifier                       ──→ cr.reuse_pattern
```
