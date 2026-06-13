# Retention Sweep 스케줄링 가이드 (Retention Scheduling Guide)

본 문서는 `tube-scout admin retention-sweep` 의 *주기적 실행을 운영자 cron 으로
설정하는 절차*를 안내한다.

> **핵심 설계 원칙**: `tube-scout` 도구 자체는 **자동 삭제를 실행하지 않는다**.
> 이 가이드는 운영자가 자신의 cron 을 통해 **dry-run → 검토 → 수동 apply** 3단계
> 절차를 주기적으로 수행하는 방법을 다룰 뿐이다.
> **automatic deletion is forbidden by design.**

---

## 전제 조건

1. `tube-scout` 0.7.0 이상 설치 완료 (`uv sync` lean baseline 충분).
2. 삭제 대상 학과 데이터 디렉토리(`data/<alias>/`) 존재.
3. `~/.local/share/tube-scout/` 쓰기 권한 (감사 로그 위치).
4. 운영자가 `/etc/crontab` 또는 `crontab -e` 편집 권한 보유.

---

## 권장 절차: Dry-run → 검토 → 수동 Apply

모든 파기 전에 반드시 이 3단계를 거친다.

### 1단계: Dry-run (영향 범위 확인)

```bash
tube-scout admin retention-sweep \
  --department nursing \
  --dry-run
```

출력 예:

```
[DRY-RUN] Tier 1 (90d): 12 rows in processing_status, 8 transcript JSON files
[DRY-RUN] Tier 2 (365d): 3 comparison_results rows (cascade: 3 match_spans)
No actual deletion performed.
```

dry-run 은 영향 행·파일 수만 출력하며, 실제 삭제를 수행하지 않는다.

### 2단계: 검토

dry-run 결과를 보고 다음을 확인한다:

- 삭제 예정 Tier 1 행이 예상 범위(90일 이전 처리 완료 영상) 안에 있는가?
- Tier 2 삭제 대상 페어가 모두 `review_status` 확정(CONFIRMED_DUPLICATE /
  FALSE_POSITIVE) 상태인가? 아직 PENDING 인 페어가 포함되어 있으면 먼저
  검토를 완료한다.
- Tier 3 (HTML 보고서 / export / 감사 로그) 는 dry-run 결과에 **절대** 포함되지
  않아야 한다.

### 3단계: 수동 Apply

검토 후 실 삭제를 결정하면 `--reason` 인자와 함께 실행한다:

```bash
tube-scout admin retention-sweep \
  --department nursing \
  --reason "정기 보존주기 만료 삭제 — 2026-06 sweep"
```

삭제 결과는 `~/.local/share/tube-scout/deletion-audit.csv` 에 append-only 로
기록된다.

---

## cron 설정 예시

> cron 은 **dry-run 단계만** 자동화한다. 실 삭제(`--reason` apply)는 운영자가
> dry-run 결과를 검토한 뒤 직접 실행한다.

### 월 1회 dry-run 보고 (매월 1일 오전 9시)

```crontab
0 9 1 * * /home/operator/.venv/bin/tube-scout admin retention-sweep \
  --department nursing \
  --dry-run \
  >> /var/log/tube-scout-dry-run.log 2>&1
```

로그를 이메일로 수신하려면 cron 서버의 `MAILTO` 설정을 활용한다:

```crontab
MAILTO=kjeong@bhug.ac.kr
0 9 1 * * /home/operator/.venv/bin/tube-scout admin retention-sweep \
  --department nursing \
  --dry-run
```

### 여러 학과를 순차 실행

```crontab
0 9 1 * * for dept in nursing nutrition; do \
  /home/operator/.venv/bin/tube-scout admin retention-sweep \
    --department $dept --dry-run; \
done >> /var/log/tube-scout-dry-run.log 2>&1
```

---

## 금지 사항 (Forbidden Patterns)

다음 패턴은 **운영 규칙 위반**이다:

```bash
# ❌ 금지 — cron 에서 직접 --reason apply 실행
0 9 1 * * tube-scout admin retention-sweep \
  --department nursing \
  --reason "자동 삭제"          # 자동 삭제는 설계상 금지
```

`retention-sweep` 에 `--reason` 을 붙인 cron 은 **운영 정책 위반**이다.
운영자 서명 없는 자동 파기는 감사 무결성을 훼손한다.

---

## 보존 기한 참조

| Tier | 기한 | 삭제 대상 |
|------|------|-----------|
| Tier 1 (Raw) | 90일 | `processing_status`, `fingerprint_hashes`, `audio_fingerprint`, `quality_results` 행 + transcript JSON + embeddings 행 |
| Tier 2 (Analysis) | 365일 | `comparison_results` 행 (cascade: `match_spans`, `reuse_review_status`) |
| Tier 3 (Records) | 1825일 / 보존 | HTML 리포트, export, `deletion-audit.csv` — **파기 불가** |

보존 기한 정의의 전체 권위는 `docs/data-retention-policy.md` 를 참조한다.

---

## 관련 CLI 서브커맨드

| 커맨드 | 설명 |
|--------|------|
| `tube-scout admin retention-sweep --dry-run` | 만료 대상 스캔 (삭제 없음) |
| `tube-scout admin retention-sweep --reason "..."` | 실 삭제 (운영자 직접 실행만 허용) |
| `tube-scout admin purge-video --video-id <id> --reason "..."` | 단일 영상 완전 파기 |
| `tube-scout admin purge-professor --name "..." --reason "..."` | 교수 단위 파기 |
| `tube-scout admin cleanup-source --department <alias>` | Tier 0 원본 사본 회수 |

---

## 관련 문서

- `docs/data-retention-policy.md` — Tier 정의 + 보존 기한 권위
- `docs/reuse-metrics-guide.md` — 재사용 의심 분류기 해설
- `specs/025-data-lifecycle-deletion/` — 구현 상세 (spec 025)
