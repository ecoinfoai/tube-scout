# 데이터 보존·삭제 정책 (Data Retention Policy)

본 문서는 `tube-scout` 가 생성·관리하는 재사용 감사(reuse-audit) 데이터를
**어떤 등급**으로 분류하고 **얼마나 보존**하며 **어떤 순서**로 파기할 수 있는지
정의한 *단일 정책 권위 문서*다.

`RetentionConfig` 기본값(`tier1_days=90`, `tier2_days=365`, `tier3_days=1825`)은
본 문서의 숫자를 정확하게 반영한다 — 정책과 코드가 불일치하면 본 문서가 권위다.

법적 근거: 개인정보 보호법 제21조 (보유기간 경과 시 지체 없는 파기 의무),
제36조 (정정·삭제 요구권 — 단, 다른 법령·기관 규정이 수집을 명시한 경우 예외).
본 시스템의 판정 기록(Tier 3)은 기관 감사 기록으로서 교수 개인의 삭제 요구
대상이 아니다. 보존기한은 2026-06-13 운영자 결정으로 확정되었으며(Tier 1 = 90일,
Tier 2 = 365일, Tier 3 = 1825일), 기관 규정 개정 등으로 변경이 필요하면 본 문서를
갱신하고 `RetentionConfig` / retention-sweep 설정값을 함께 조정한다.

---

## 범위 (Scope)

**포함**: 재사용 감사 데이터 표면 — SQLite `content_reuse.db` 테이블, transcript
JSON, `embeddings.parquet`, HTML 리포트, CSV/XLSX/JSON export, 마이그레이션 백업.

**제외**: sentiment 분석, topic 분석, EQS 분석 데이터. 본 정책은 *재사용 감사
파이프라인(spec 007~025)* 에만 적용된다.

---

## 운영 모델 (Operating Model)

- **단일 관리자 모델**: 학과별 계정·권한 분리(RBAC) 없이 **교무과 또는 지정
  운영자**가 모든 작업을 직접 수행한다 (2026-06-13 운영 결정).
- 입력 원본 영상(Tier 0)의 **원본 보존 책임은 교무과**에 있다. 본 시스템이
  보유하는 영상 파일은 분석용 작업 사본(working copy)이며, 삭제 후 재분석이
  필요하면 교무과에서 재수령한다.
- 교수 본인의 삭제 요구는 시스템 self-service 로 처리하지 않는다. 기관
  개인정보보호책임자가 제36조 예외 해당 여부를 판단·승인한 뒤, 운영자가 CLI 로
  집행한다. 모든 파기 집행은 `deletion-audit.csv` 에 기록되며 그 기록 자체는
  Tier 3 으로 영구 보존된다.

---

## 비대칭 원칙 (Asymmetry Principle)

> **원본(raw)·중간(analysis) 데이터는 파기 가능하다. 판단 기록(judgment
> records)은 파기할 수 없다.**

분류기가 내린 등급·감사관의 판정·운영자의 삭제 사유 기록은 책임 소재 추적을 위해
영구 보존한다. 대용량 원본 파일과 중간 계산 결과는 보존 기한 이후 삭제할 수 있다.

---

## 데이터 등급 정의 (Tier Definitions)

아래 표가 본 정책의 *유일한 숫자 기준*이다. `RetentionConfig` 기본값이 이 표를
그대로 구현한다.

| Tier | 이름 | 보존 기한 | 파기 가능 여부 | 비고 |
|------|------|-----------|----------------|------|
| **Tier 0** | 원본 (Source) | 수집 확인 후 즉시 | 운영자 명시 승인 필요 | 원본 mp4 작업 사본 — `cleanup-source` 전용 |
| **Tier 1** | 원시 (Raw) | **90일** | 가능 | 수집·전처리 산출물 |
| **Tier 2** | 분석 (Analysis) | **365일** (1년) | 가능 | 비교·결과 산출물 |
| **Tier 3** | 기록 (Records) | **1825일** (5년) | **불가** | 최종 보고서 + 감사 로그 |

> 숫자 요약: Tier 1 = **90일**, Tier 2 = **365일**, Tier 3 = **1825일**

---

## 삭제 표면 상세 (Deletion Surfaces)

### Tier 0 — 원본 (Source)

`cleanup-source` 서브커맨드 전용. 2-step 확인 절차 필수.

| 데이터 | 위치 / 식별자 | 비고 |
|--------|---------------|------|
| 원본 mp4 작업 사본 | spec 017 `source_video_cleanup` 경로 | 스트리밍 원본 아님 — Takeout 내부 복사본 |

### Tier 1 — 원시 데이터 (Raw, 90일)

보존 기한 기준 컬럼: 각 테이블의 `created_at` 또는 `processed_at`.

**SQLite `content_reuse.db` 테이블 행**:

| 테이블 | video_id 컬럼 | timestamp 컬럼 | 비고 |
|--------|---------------|----------------|------|
| `processing_status` | `video_id` | `processed_at` | 처리 상태 이력 |
| `fingerprint_hashes` | `video_id` | `created_at` | 오디오 fingerprint 해시 |
| `audio_fingerprint` | `video_id` | `created_at` | 오디오 fingerprint BLOB |
| `quality_results` | `video_id` | `created_at` | 품질 판정 결과 |

**파일 산출물**:

| 데이터 | 위치 패턴 | 비고 |
|--------|-----------|------|
| Transcript JSON | `data/<alias>/02_analyze/transcripts/<video_id>.json` | 분석 중간 자막 |
| Transcript JSON (collect) | `data/<alias>/01_collect/<alias>/transcripts/<video_id>.json` | 수집 단계 자막 |
| Transcript JSON (normalized) | `data/<alias>/01_collect/<alias>/transcripts_normalized/<video_id>.json` | 정규화 자막 |
| Embeddings Parquet 행 | `data/<alias>/02_analyze/reuse/embeddings.parquet` | 해당 video_id 행만 rewrite |

### Tier 2 — 분석 데이터 (Analysis, 365일)

보존 기한 기준 컬럼: `created_at` 또는 `evaluated_at`.

**SQLite `content_reuse.db` 테이블 행**:

| 테이블 | 관련 컬럼 | timestamp 컬럼 | 비고 |
|--------|-----------|----------------|------|
| `comparison_results` | `video_a_id` / `video_b_id` | `evaluated_at` / `created_at` | 재사용 비교 결과; `match_spans` 는 `ON DELETE CASCADE` 자동 정리 |
| `match_spans` | (cascade) | — | `comparison_results` 삭제 시 자동 삭제 |
| `reuse_review_status` | `video_a_id` / `video_b_id` | — | 명시 삭제 (`comparison_results` 연동) |
| enrichment 컬럼 | `comparison_results.suspicion_score` 등 | — | 행 삭제 시 함께 파기 |

### Tier 3 — 기록 (Records, 1825일 / 5년, **파기 불가**)

| 데이터 | 위치 | 비고 |
|--------|------|------|
| HTML 보고서 | `data/<alias>/02_analyze/content/reports/` | 운영자 facing 최종 산출물 |
| CSV export | `data/<alias>/02_analyze/content/exports/*.csv` | 재생성 가능이나 감사 목적 보존 |
| XLSX export | `data/<alias>/02_analyze/content/exports/*.xlsx` | 동일 |
| JSON export | `data/<alias>/02_analyze/content/exports/*.json` | 동일 |
| `deletion-audit.csv` | `~/.local/share/tube-scout/deletion-audit.csv` | append-only, **절대 삭제 불가** |

`deletion-audit.csv` 는 모든 파기 사유·운영자·타임스탬프를 append-only 로 기록하는
*기관 감사 로그*다. flock + 0o600 권한으로 보호되며, Tier 3 보존 기한 적용 대상에서도
제외된다 — **영구 보존**.

---

## 삭제 절차 원칙 (Deletion Principles)

1. **자동 삭제 금지**: 모든 파기는 운영자가 직접 CLI 를 실행한다. 자동 스케줄러가
   실제 파기를 트리거하는 것은 금지다 (스케줄링 가이드: `docs/retention-scheduling-guide.md`).

2. **사유 필수**: `--reason` 인자 없이 파기 명령을 실행할 수 없다.

3. **멱등 재실행**: 이미 삭제된 데이터에 대해 파기 명령을 재실행하면 에러 없이 완료된다.

4. **Dry-run 선행 의무**: 실 삭제 전 `--dry-run` 으로 영향 범위를 먼저 확인한다.

5. **Tier 3 차단**: `data_deletion` 엔진은 HTML 리포트·export·감사 CSV 를
   삭제 대상에 포함시키지 않는다 — 코드 경계에서 강제.

### 즉시 파기 사유 (보존기한과 무관)

- **오귀속·오수집 정정**: 다른 교수의 영상이 잘못된 학과/교수로 수집된 경우.
  정확성 원칙 위반의 시정이므로 Tier 0~3 전부, 마이그레이션 백업(`.bak`) 포함
  완전 파기가 정당하다. 민감 정정 후에는 백업도 함께 점검·삭제한다
  (`tube-scout doctor` 의 *Migration backup retention* / *Backup plaintext residue*
  probe 로 잔존 여부 확인).
- **FALSE_POSITIVE 확정 페어**: Tier 2 보존기한과 무관하게 즉시 파기 가능.

---

## 파기 명령 (CLI)

| 명령 | 대상 | 등급 |
|---|---|---|
| `tube-scout admin cleanup-source --department <alias> [--dry-run]` | 파생 완결된 원본 영상 (2-step 확인 — 실패 영상 자동 보존) | Tier 0 |
| `tube-scout admin purge-video <video_id> --tier {raw\|analysis\|all} --reason <사유>` | 영상 1건의 파생 데이터 (`all` 은 오귀속 정정 전용) | Tier 1~3 |
| `tube-scout admin purge-professor <name> --tier {raw\|analysis} --reason <사유>` | 교수 1명의 파생 데이터 (`all` 미제공 — Tier 3 보호) | Tier 1~2 |
| `tube-scout admin retention-sweep --department <alias> [--dry-run]` | 보존기한 만료 Tier 1/2 일괄 파기, Tier 3 은 목록만 보고 | Tier 1~2 |

모든 파기는 `--reason` 필수이며 `deletion-audit.csv` 에 집행자·일시·사유·대상이 기록된다.

---

## 관련 문서

- `docs/retention-scheduling-guide.md` — `retention-sweep` cron 실행 절차
- `docs/reuse-metrics-guide.md` — 재사용 의심 분류기 메트릭 해설
- `specs/025-data-lifecycle-deletion/` — 구현 상세 (spec 025)

---

*최종 갱신: 2026-06-13 (보존기한 확정 — Tier 1 90일 / Tier 2 365일 / Tier 3 1825일)*
