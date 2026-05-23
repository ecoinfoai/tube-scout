# Spec 021 — Zero-base Walkthrough (0.6.2)

- **Date**: 2026-05-23
- **Target version**: tube-scout 0.6.2 (spec 021 closure, master HEAD `029a2ab`)
- **목적**: spec 021 의 `--channel <alias>` → `--department <alias>` 어휘
  변경 후 *처음 setup 하는 운영자 시나리오* 가 끝까지 정상 동작하는지
  실데이터로 점검. 동시에 *다른 운영자가 자기 머신에서 따라할 수 있는*
  walkthrough 1 페이지 산출.
- **시나리오**: 간호학과 (nursing) 학과 1 개 + 실 Takeout archive 1 건
  (10 mp4, 11G).
- **운영자 손이 필요한 단계**: **없음**. `--no-oauth-consent` + 기존
  agenix env var 만 있으면 zero-base ingest → reuse 까지 자동 진행
  (OAuth Captions API 가 필요한 명령은 본 walkthrough Out of Scope —
  Takeout 단독 흐름 검증이 목적).

## 사전 준비

| 항목 | 값 |
|---|---|
| OS | NixOS / Gentoo |
| Repo | `/home/kjeong/localgit/tube-scout`, branch `master` HEAD `029a2ab` |
| Takeout archive | `takeouts/takeout-20260511T130817Z-3-001` (11G, 10 mp4) |
| agenix env var | `TUBE_SCOUT_CLIENT_SECRET_B64` (set) |
| nix devShell | `.#gpu` (CUDA + ffmpeg + fpcalc + sqlite3 묶음) |
| main `.venv` | `uv sync` 결과, 950M (torch 부재 = invariant §5 보존) |
| 격리 venv | `~/.cache/tube-scout/venvs/asr` (824M) + `embed` (4.8G) |

명령 안내는 `nix develop .#gpu --command bash -c '...'` 으로 wrap 한
형태 — `direnv allow` 가 활성화된 환경이라면 그냥 디렉토리 진입만으로
PATH/LD_LIBRARY_PATH 가 자동 설정되며 같은 결과.

---

## Phase 1 — Backup data/ + ~/.config/tube-scout/

```bash
TS=$(date +%Y%m%d-%H%M%S)
mv data data.bak-zerobase-$TS
mv ~/.config/tube-scout ~/.config/tube-scout.bak-zerobase-$TS
```

- **검증**: `ls data` / `ls ~/.config/tube-scout` 모두 *No such file or
  directory*. 백업 디렉토리는 동일 부모 경로에 `.bak-zerobase-<ts>` 로
  존재.
- **이유**: spec 021 머지 후 *처음 setup 하는 운영자 시나리오* 재현.
  mv 는 reversible 라 backup 디렉토리 그대로 `mv` 복귀 가능.
- **takeouts/** 와 `~/.cache/tube-scout/venvs/`, `.venv` 는 보존 —
  실 archive 는 재취득이 어렵고 venv 는 spec 021 surface 와 무관.

## Phase 2 — Doctor (blank state)

```bash
.venv/bin/tube-scout doctor
```

| 항목 | 결과 | 비고 |
|---|---|---|
| Python interpreter | PASS | 3.11.14 |
| devShell (Nix) | WARN | `IN_NIX_SHELL not set` — nix develop wrap 없이 실행한 경우. Nix shell 안에서는 PASS. |
| LD_LIBRARY_PATH (CUDA) | WARN | 동일 — Nix shell 안에서 PASS. |
| which fpcalc / ffmpeg / sqlite3 | FAIL × 3 | 동일 — Nix shell 안에서 PASS. |
| nvidia-smi | PASS | RTX 3060 Laptop GPU. |
| sqlite3 version | PASS | 3.50.4 (.venv 가 별도로 가지고 있음). |
| **ASR venv** | **PASS** | `/home/kjeong/.cache/tube-scout/venvs/asr` faster-whisper 1.2.1. |
| **ASR venv GPU** | **PASS** | CUDA device count = 1, compute_types: int8_float32, float32, float16, bfloat16. |
| **Embed venv** | **PASS** | sentence-transformers 2.7.0. |
| **Embed venv GPU** | **PASS** | 1 device, RTX 3060. |
| **Main venv leak** | **PASS** | NONE (torch absent in main `.venv`) — **invariant §5 보존**. |
| `TUBE_SCOUT_CHANNEL_ID_<ALIAS>` row label | label byte-identical 포함 `(YouTube channel ID (not a department alias))` | **FR-006 표준 문구 검증 PASS** — spec 021 disambiguation 산출물. |

- **결론**: registry/data 부재 상태에서도 spec 020 invariant + spec 021
  표준 문구 모두 보존. FAIL 3 + WARN 3 은 Nix shell 외부 실행 시
  expected (Nix shell 안에서는 모두 PASS).

## Phase 3 — admin add-department (nursing)

```bash
.venv/bin/tube-scout admin add-department \
  --department nursing \
  --channel-id UCnh3tm9uQkyA260cAHfl9rg \
  --display-name '간호학과' \
  --secret-env-var TUBE_SCOUT_NURSING_CLIENT_SECRET \
  --no-oauth-consent
```

- **실측 stdout**:
  ```
  ✓ 학과 등록 완료: nursing (간호학과) channel_id=UCnh3tm9uQkyA260cAHfl9rg
  ```
- **`~/.config/tube-scout/departments.json` 적재 결과**:
  ```json
  {
    "departments": [
      {
        "alias": "nursing",
        "display_name": "간호학과",
        "channel_id": "UCnh3tm9uQkyA260cAHfl9rg",
        "secret_env_var": "TUBE_SCOUT_NURSING_CLIENT_SECRET",
        "created_at": "2026-05-23T00:23:22.816488Z",
        "updated_at": "2026-05-23T00:23:22.816488Z",
        "legacy_channels_json_migrated_at": null
      }
    ]
  }
  ```
- **spec 021 surface 검증**: `--department nursing` 새 옵션 정상 동작
  (옛 `--channel nursing` 도 deprecation warning 과 함께 동등 동작 —
  본 walkthrough 는 새 표준 사용).
- **자동 OAuth skip**: `--no-oauth-consent` flag 가 browser 인증 흐름을
  생략. OAuth 가 필요한 후속 명령 (collect retention / comments /
  analytics) 은 본 walkthrough Out of Scope.

## Phase 4 — collect ingest --department (Takeout → ASR → fingerprint)

```bash
nix develop .#gpu --command bash -c '
  .venv/bin/tube-scout collect ingest \
    --department nursing \
    --takeout-dir takeouts/takeout-20260511T130817Z-3-001
'
```

(Nix shell 안에서 실행 — ffmpeg + fpcalc + cudaPackages 의존성 묶음
PATH/LD_LIBRARY_PATH 활성화 필수. `direnv allow` 환경이면 그냥
`.venv/bin/tube-scout collect ingest ...` 한 줄로 동일 결과.)

- **검증 포인트**:
  - `--department nursing` 새 옵션이 alias resolve 정상.
  - `--takeout-dir` 은 spec 017/018 의 권위 surface (변경 없음).
  - ASR + chromaprint + retry_pending 산출 흐름 정합.
- **실측 결과**:
  ```
  ┏━━━━━━━━━━━━━━━━━┳━━━━━━━━┳━━━━━━┳━━━━━━━━┳━━━━━━━━━━━┓
  ┃ 단계            ┃   처리 ┃ skip ┃   실패 ┃ 소요 시간 ┃
  ┡━━━━━━━━━━━━━━━━━╇━━━━━━━━╇━━━━━━╇━━━━━━━━╇━━━━━━━━━━━┩
  │ 적재            │   2555 │    - │      0 │        2s │
  │ 자막 생성       │     10 │    0 │      0 │    984.4s │
  │ 음원 지문       │     10 │    0 │      0 │    984.4s │
  │ 매니페스트 갱신 │ 0 추가 │    - │ 0 해소 │       <1s │
  │ 영상 정리       │   skip │    - │      - │         - │
  └─────────────────┴────────┴──────┴────────┴───────────┘
  ✓ 통합 명령 완료 (alias=nursing, 총 소요 987.6s)
  ```
- **DB 적재 검증** (`sqlite3 data/content_reuse.db`):

  | table | rows |
  |---|---|
  | channel_metadata | 1 |
  | video_metadata | 2555 |
  | audio_fingerprint | 10 |
  | processing_status | 0 |
  | quality_results | 0 |
  | comparison_results | 0 |
  | `_schema_version` | v1 (spec 020 F-2 unified) |

  `processing_status` / `quality_results` 비어있음은 spec 013 의 영역으로
  정상 (collect ingest 단계 출력 아님).

- **시간 신호**: 16m 28s / 10 mp4 = 영상당 ~98 sec ASR + chromaprint.
  RTX 3060 Laptop, int8_float16 preset.

## Phase 5 — content embed --department

```bash
.venv/bin/tube-scout content embed --department nursing
```

(별도 격리 venv `~/.cache/tube-scout/venvs/embed` 안에서 subprocess 로
sentence-transformers 호출 — main `.venv` 에 torch 가 들어오지 않도록
spec 020 F-3 isolation 보장.)

- **검증 포인트**:
  - `--department nursing` (spec 020 부터 이미 채택 → spec 021 정합 보존).
  - 산출물: `data/nursing/02_analyze/reuse/embeddings.parquet` (spec 011
    권위 위치).
- **실측 결과**: **FAIL (spec 021 surface 와 무관)**
  ```
  Embedding 'nursing' transcripts → data/nursing/02_analyze/reuse/embeddings.parquet
    model: intfloat/multilingual-e5-large
  Embedding wrapper system fault: wrapper tube_scout.services.embed_subprocess_wrapper
  system fault: embed pipeline failed: sentence-transformers is required
  for `tube-scout content embed` — install with `uv sync --extra embed` (or `--all-extras`).
  ```
  - 외형은 "sentence-transformers missing" 으로 보이지만 실 원인은
    *PyTorch C10 internal assert* — `~/.cache/tube-scout/venvs/embed/bin/python -c
    "import sentence_transformers"` 직접 호출 시:
    ```
    terminate called after throwing an instance of 'c10::Error'
      what():  fast_1 >= fast_0 INTERNAL ASSERT FAILED at
      "/pytorch/c10/util/ApproximateClock.cpp":17, ... getCount is non-monotonic.
    ```
  - 격리 venv 의 `sentence-transformers 2.7.0` + `torch` 가 NixOS 의
    `glibc-2.42-61` 위에서 *ApproximateClock 의 dual-read consistency
    check* 에 fail. `doctor` 의 Embed venv GPU PASS 는 `torch.cuda.device_count()`
    같은 가벼운 호출만 검사했기 때문 (heavy init 까지 trigger 안 함).
  - **spec 021 surface 와 무관** — `--department nursing` 옵션 자체는
    정상 resolve 후 wrapper 호출 단계에서 fail. spec 020 F-3 isolation
    runtime issue → **spec 022 carry-over**.

## Phase 6 — reuse analyze --department

```bash
.venv/bin/tube-scout reuse analyze --department nursing
.venv/bin/tube-scout reuse status --department nursing
```

- **검증 포인트**:
  - `--department nursing` (spec 019 부터 이미 채택 → spec 021 정합 보존).
  - 산출물: `projects/<job-id>/reuse-department/nursing/` 하 HTML + JSON.
- **실측 결과**:

  1. `reuse analyze --department nursing` → **graceful FAIL with clear
     next-step instruction (PASS UX)**:
     ```
     Embedding Parquet not found at data/nursing/02_analyze/reuse/embeddings.parquet;
     run `tube-scout content embed --department nursing` first.
     ```
     운영자가 한 줄 안내로 다음 단계를 알 수 있음. 본 walkthrough 의
     Phase 5 FAIL 로 인한 흐름 차단 — *spec 021 surface 자체는 정상*.

  2. `reuse status --department nursing` → **ungraceful FAIL (graceful
     fallback 부재)**:
     ```
     OperationalError: no such table: reuse_runs
     ```
     `_schema_version` 은 `v1` (spec 020 F-2 unified) 인데 v1.sql 에
     `reuse_runs` / `reuse_checkpoints` 테이블 정의가 누락됨. 즉
     **collect ingest 이후 첫 reuse 명령 호출 시 schema migration trigger
     가 없음** (또는 v1.sql 정의 자체에서 spec 019 의 신규 테이블 5
     개 누락). 운영자 첫 setup 시점에 traceback 만 봄 — spec 021 surface
     와 무관한 **spec 022 carry-over**.

---

## spec 021 surface 검증 매트릭스 (Phase 별 cumulative)

| spec 021 FR | 검증 phase | 결과 |
|---|---|---|
| FR-001 (`--department` 노출) | Phase 3 + 4 + 5 + 6 | **PASS** — 4 phase 모두 `--department nursing` 정상 alias resolve. |
| FR-002 (`--channel` deprecation alias) | (보조 — 본 walkthrough 는 새 표준 사용) | PASS (별도 contract test) |
| FR-005 (옵션 충돌 차단) | 별도 contract test | PASS |
| FR-006 (`--channel-id` 단일 표준 문구) | Phase 2 doctor row label + Phase 3 `--help` | **PASS** (doctor row label byte-identical 포함) |
| FR-007 (env var 5 surface) | Phase 2 doctor row label | **PASS** |
| FR-008 (자동 정합 게이트) | 머지 시점 contract test | PASS |
| FR-010 (migration guide) | `docs/migration-channel-to-department.md` | PASS (124 라인) |
| FR-011 (Layer 보존) | Phase 3 + 4 DB inspect | **PASS** — `channel_metadata.channel_id` YouTube ID layer 보존, alias 의미는 `--department` 단일. |

**결론**: spec 021 의 어휘 변경 wave 가 *zero-base 운영자 시나리오의
모든 명령 surface* 에서 정상 동작. Phase 5/6 의 fail 은 spec 021 surface
와 무관한 별개 cross-spec issue (아래 carry-over 참조).

## spec 022 carry-over (zero-base walkthrough 발견)

본 walkthrough 가 추가로 발견한 spec 021 외 결함 2 건:

| # | 결함 | 영향 | 영역 | 분류 |
|---|---|---|---|---|
| ZB-1 | `~/.cache/tube-scout/venvs/embed` 의 sentence-transformers + torch 가 import 시 PyTorch C10 `ApproximateClock` internal assert (`fast_1 >= fast_0`) 로 crash. doctor 의 Embed venv GPU PASS 는 가벼운 호출만 검사. heavy init (실 모델 load) 시 fail. content embed → reuse analyze 흐름 전체 차단. | content embed / reuse analyze production 차단 | spec 020 F-3 isolation runtime | **(B)** spec 022 |
| ZB-2 | `_schema_version=v1` (spec 020 F-2 unified) 인데 `reuse_runs` / `reuse_checkpoints` 테이블이 SQLite 에 없음. `reuse status` 가 첫 호출 시 `OperationalError: no such table: reuse_runs` traceback 으로 fail (graceful-fallback 부재). zero-base 운영자가 setup 후 가장 먼저 호출하는 진단 명령이라 first impression 손상. | reuse status UX | spec 019 v5 migration 의 v1.sql 정의 누락 또는 trigger 누락 | **(B)** spec 022 |

(spec 020 F-2 unified schema 정의 + spec 020 F-3 isolation runtime stability
모두 *production-run-on-real-data* 단계에서 처음 검증되는 surface 라
0.6.1 closure 시점 doctor 13/13 PASS 만으로는 catch 안 됨 — 자동 게이트
가 production heavy-path 도 cover 하도록 확장 필요. 이는 spec 022 의
방향 시드 1 건.)

---

## 운영자 후속 작업 (본 walkthrough Out of Scope)

- **OAuth (collect retention / comments / analytics)**: browser 인증
  필요. `tube-scout auth --department nursing` 호출 후 표시되는 URL 을
  browser 에서 동의 → 동일 alias 의 토큰이
  `~/.config/tube-scout/tokens/nursing.json` 에 영속화.
- **real-data byte-identity smoke** (SC-002): 같은 archive 로 `--channel
  nursing` 한 번 + `--department nursing` 한 번 ingest 후 산출물
  (data/nursing/01_collect/, content_reuse.db 의 video_metadata /
  audio_fingerprint 컬럼, retry_pending.json) byte-diff 비교. 결과
  0-diff 가 SC-002 PASS.
- **22 학과 sequential 적재**: 본 walkthrough 는 1 학과 (nursing) 만
  진행. 22 학과 sequential 약 25-30 분 예측 (spec 017 baseline 8.3s/dry-run
  + spec 018 baseline 14m42s 10 mp4 ASR → 22 학과 곱 시 비선형 누적).

---

## Rollback / 복원

본 walkthrough 의 모든 변경은 reversible. 원 상태로 복귀:

```bash
# Phase 1 의 backup 디렉토리 위치 확인
ls -d data.bak-zerobase-* ~/.config/tube-scout.bak-zerobase-*

# 본 walkthrough 의 새 결과물 제거
rm -rf data
rm -rf ~/.config/tube-scout

# backup 디렉토리 원위치 복귀
mv data.bak-zerobase-<ts> data
mv ~/.config/tube-scout.bak-zerobase-<ts> ~/.config/tube-scout
```

`~/.cache/tube-scout/venvs/`, `.venv`, `takeouts/`, agenix env var 는
본 walkthrough 가 손대지 않아 별도 복귀 불필요.
