# 간호학과 강의영상 자막·지문 추출 파이프라인 (nursing_pipeline)

부산보건대 간호학과 강의영상 채널의 Google Takeout 아카이브에서 **자막(caption)**
과 **오디오 지문(audio fingerprint)** 을 tube-scout으로 추출해 SSD 저장소에
적재하는 절차 문서. title-forge 연동은 본 문서 범위 밖(자막이 쌓인 뒤 별도 진행).

작성일: 2026-07-08 · 대상 채널: `부산보건대 간호학과 강의영상 채널`
(채널 ID `UCnh3tm9uQkyA260cAHfl9rg`, 별칭 `nursing`)

---

## 1. 전체 그림

HDD-3.6T에 압축된 강의 영상 수천 개에서 두 가지를 뽑는다.

- **자막**: 영상 음성을 텍스트로 받아쓴 것. `faster-whisper`(AI 음성인식)로 생성.
  영상 1개당 JSON 파일 1개.
- **지문**: 오디오를 요약한 짧은 코드값. 중복 업로드 판별용. `chromaprint`가 생성.
  파일이 아니라 **DB(`content_reuse.db`)의 `audio_fingerprint` 테이블 행**으로 저장.

순서:

> tube-scout이 자막·지문을 만든다 → (후속) title-forge가 자막을 읽어 제목을 만든다

**핸드오프 검증됨**: tube-scout이 쓰는 자막 JSON은
`{"segments":[{"start","end","text"}, ...]}` 구조
(`services/unified_ingest.py:181`, `services/asr.py:671`)이고,
title-forge는 `payload["segments"]`에서 `start`+`text`만 읽는다
(`title_forge/transcript.py:60-77`). 포맷 변환 없이 그대로 소비 가능하며,
title-forge는 tube-scout DB를 절대 열지 않고(헌법 VI) 자막 JSON + Takeout CSV만 읽는다.

---

## 2. 디스크 역할 분담

| 역할 | 장치 | 마운트 | 여유 | 규칙 |
|---|---|---|---|---|
| 원본 창고 | HDD-3.6T `sdb` | `/mnt/hdd-3_6t` | 1.3T | **읽기 전용** — 끝까지 보존, 쓰기/삭제 금지 |
| 제외(수명 임박) | HDD-1.8T `sda` | `/mnt/hdd-1_8t` | — | **사용 안 함** |
| 작업대(스테이징) | HDD-372G `sdc` | `/mnt/hdd-372g` | 371G | 영상을 잠깐 펼쳐 처리 후 삭제(웨이브) |
| 결과 보관소 | NVMe SSD | `/home` (`~`) | 285G | 자막·지문·DB **영구 저장**, LUKS 암호화 |

핵심: 무거운 영상 원본은 HDD에 두고, 오래 보관할 결과물(자막·지문·DB)만 SSD로 보낸다.

---

## 3. 원본 아카이브의 실체

`/mnt/hdd-3_6t/gdrive/` 안의 파일은 독립적인 압축파일 249개가 **아니라**,
하나의 Google Takeout 내보내기(총 **2.4 TB**)를 10.6 GB씩 **249조각으로 분할**한 것이다.

```
takeout-20260511T130817Z-3-001.zip   (~10.6 GB)
...
takeout-20260511T130817Z-3-249.zip   (~10.6 GB)
takeout-20260511T130817Z-001.zip     (75 KB — archive_browser.html만, 무시)
```

내부 구조(조각별로 `Takeout/YouTube 및 YouTube Music/` 하위):

```
채널/채널.csv                        # 채널 메타(단일 채널 확인됨)
동영상 메타데이터/동영상.csv, 동영상(1).csv, ...  # 영상 목록(제목↔ID 매핑)
동영상/*.mp4                         # 실제 영상 파일
```

**함정**: tube-scout은 `동영상 메타데이터/*.csv`의 제목으로 mp4를 video_id에
매핑한다. 조각 일부만 풀면 해당 CSV가 없는 영상은 매핑 실패로 skip된다.
→ **CSV를 먼저 전량 확보**한 뒤 mp4 웨이브를 돈다(§6 단계 1).

**복사 불필요**: `unzip`은 원본을 읽기만 하므로 3.6T→372G로 직접 해제한다.

---

## 4. 웨이브(wave) 방식

전체 영상 2.4 TB > 작업대 372 GB 이므로 한 번에 다 못 올린다. 조각 10개
(~100 GB)씩 처리하는 묶음을 "웨이브"라 부른다. 249÷10 ≈ **25 웨이브**.

```
[1] 조각 10개의 mp4를 작업대에 압축 해제  (~100 GB)
      ↓
[2] tube-scout이 자막·지문을 뽑아 SSD/DB에 저장
      ↓
[3] 처리 끝난 mp4를 작업대에서 삭제(공간 회수)   ← 자막·지문은 이미 저장됨
      ↓
[4] 다음 조각 10개로 반복
```

mp4를 지워도 안전한 이유: 자막·지문은 SSD/DB에 영구 저장됐고, 영상 원본은
3.6T 창고에 그대로 남아 재추출 가능하기 때문.

---

## 5. 멱등성(idempotent) — 중단 안전성

수 일~수 주 걸리는 작업이라 정전·재부팅·에러가 날 수 있다. tube-scout은:

- 처리 전 "이 영상의 자막 JSON이 SSD에 있고 지문도 DB에 있나?"를 확인 →
  둘 다 있으면 **skip**(`unified_ingest.py:353`, spec 018).
- 실패한 영상은 `retry_pending.json`에 기록 → 다음 실행 시 **맨 앞에서 우선 재시도**
  (최대 5회, `unified_ingest.py:877`).

실무: **중단되면 똑같은 명령을 다시 실행**하면 된다. 끝난 것은 건너뛰고 안 끝난
것부터 이어서 한다. (주의: quickstart의 `collect ingest --resume` 플래그는
미구현 — 그냥 재실행이 resume이다.)

---

## 6. 실행 절차

### 실행 방식 주의 (필독)

1. `tube-scout`은 PATH에 없으므로 리포 루트(`~/localgit/tube-scout`)에서
   **`uv run tube-scout ...`** 로 실행한다.
2. **ASR(자막)은 반드시 `nix develop .#gpu` 안에서 실행한다.** default devShell은
   `LD_LIBRARY_PATH`에 CUDA 라이브러리(`libcublas.so.12` 등)가 없어 faster-whisper
   inference가 `libcublas.so.12 not found`로 **전량 실패**한다(지문은 CUDA 불필요라
   성공). `.#gpu` 셸이 cuBLAS/cuDNN/cudart/nvrtc를 `LD_LIBRARY_PATH`에 얹고, ASR
   서브프로세스가 이를 상속받아야 GPU 추론이 된다. — CLAUDE.md Consistency
   Invariant §1, audit v3 F-1 부류의 결함. 2026-07-10 파일럿에서 실측 확인.

   > ⚠️ `tube-scout doctor`의 "ASR venv GPU PASS"는 CUDA device **열거**만 검사할 뿐
   > 실제 cuBLAS **dlopen**은 검증하지 못한다(latent gap). doctor의
   > `LD_LIBRARY_PATH (CUDA) WARN: set but no cuda/cudnn/cublas entry found` 행이
   > 실제 예고 신호다. 이 WARN이 보이면 반드시 `.#gpu` 셸에서 실행할 것.

### 환경 변수

```bash
export SRC=/mnt/hdd-3_6t/gdrive             # 원본 창고
export STAGE=/mnt/hdd-372g/takeout-merged   # 작업대(압축 푸는 곳)
export DATA=~/tube-scout-data/data          # SSD 결과 보관소
export ALIAS=nursing                        # 채널 별칭
mkdir -p "$STAGE" "$DATA"
```

### 단계 0 — 1회 준비

```bash
cd ~/localgit/tube-scout
uv run tube-scout doctor --sync-isolated-venvs   # 격리 venv 빌드(이미 있으면 생략 가능)
uv run tube-scout doctor --exit-code             # 환경 정상 게이트(FAIL이면 중단)
uv run tube-scout admin add-department \
  --alias "$ALIAS" --display-name "부산보건대 간호학과" \
  --channel-id UCnh3tm9uQkyA260cAHfl9rg \
  --secret-env-var TUBE_SCOUT_NURSING_CLIENT_SECRET \
  --no-oauth-consent
```

> `--secret-env-var`는 이름만 레지스트리에 기록될 뿐(OAuth 전용) 로컬 Takeout
> ingest에는 실제 값이 필요 없다. `--channel-id`는 채널 CSV에서 확인한 값.

- `--sync-isolated-venvs`: ASR 무거운 라이브러리를 `~/.cache/tube-scout/venvs/asr`에
  격리 설치(본체 `.venv`는 lean 유지 — 헌법 invariant §5).
- `--exit-code`: GPU·ffmpeg·fpcalc·CUDA 라이브러리 등을 검사, FAIL 시 종료.
- `add-department`: 채널 등록(`departments.json`). 미등록 시 ingest가 거부.

### 단계 1 — CSV만 전량 선행 추출 (몇 분)

```bash
for z in "$SRC"/takeout-20260511T130817Z-3-*.zip; do
  unzip -o -q "$z" 'Takeout/YouTube*/동영상 메타데이터/*' 'Takeout/YouTube*/채널/*' -d "$STAGE"
done
```

mp4는 건드리지 않고 작은 CSV만 뽑아 매핑 정보를 완비한다.
(로케일 확인: `echo $LANG` → `*.UTF-8`. 아니면 명령 앞에 `LANG=ko_KR.UTF-8`.)

### 단계 2 — 영상 웨이브 반복 (수 일~수 주, 무인 · tmux 권장)

```bash
parts=("$SRC"/takeout-20260511T130817Z-3-*.zip)   # 조각 249개
WAVE=10
for ((i=0; i<${#parts[@]}; i+=WAVE)); do
  # (1) 이번 웨이브 mp4만 해제
  for z in "${parts[@]:i:WAVE}"; do
    unzip -o -q "$z" 'Takeout/YouTube*/동영상/*' -d "$STAGE"
  done
  # (2) 자막·지문 추출 → SSD/DB (이미 처리한 영상은 자동 skip)
  #     반드시 .#gpu 셸 안에서 — 아니면 ASR가 libcublas.so.12 로 전량 실패
  ( cd ~/localgit/tube-scout && nix develop .#gpu --command \
      uv run tube-scout collect ingest \
        --takeout-dir "$STAGE" --department "$ALIAS" \
        --data-dir "$DATA" --db-path "$DATA/content_reuse.db" \
        --preset gpu-quantized )
  # (3) 처리한 mp4 삭제(공간 회수). 자막·지문은 이미 영구 저장됨.
  find "$STAGE" -path '*동영상/*.mp4' -delete
done
tube-scout doctor --verbose   # 최종 점검
```

`collect ingest` 옵션:
- `--takeout-dir "$STAGE"`: 압축 푼 영상 위치(여기서 읽음)
- `--department "$ALIAS"`: 채널 별칭
- `--data-dir "$DATA"` / `--db-path`: 자막·DB를 **SSD**에 저장
- `--preset gpu-quantized`: RTX 2070(8 GB)에 최적, 한국어 강의 최고 품질
  (large-v3, int8_float16). CPU만 있으면 `--preset cpu`(훨씬 느림).

### (후속, 지금은 실행 안 함) 단계 3 — title-forge

```bash
cd ~/localgit/title-forge
python -m title_forge classify \
  --takeout-dir "$STAGE" --dept 간호학과 --year 2025 --semester 1 \
  --transcripts-dir "$DATA/$ALIAS/02_analyze/transcripts" \
  --out worklist.csv
```

`--transcripts-dir`가 tube-scout이 자막을 저장한 SSD 폴더다.

---

## 7. 출력 위치 요약

`$DATA` = `~/tube-scout-data/data`, `$ALIAS` = `nursing`:

| 산출물 | 위치 |
|---|---|
| SQLite DB(지문 포함) | `$DATA/content_reuse.db` |
| 자막 JSON | `$DATA/nursing/02_analyze/transcripts/<video_id>.json` |
| 오디오 지문 | DB `audio_fingerprint` 테이블 행(파일 아님) |
| `channel_meta.json` / `videos_meta.json` | `$DATA/nursing/` |
| `retry_pending.json` | `$DATA/nursing/retry_pending.json` |
| 감사 CSV | `$DATA/nursing/` |

---

## 7-1. 파일럿 실측 (2026-07-10, 파트 001, 9영상)

- **매핑 100%**: mp4 9개 → 자막 9개(video_id 매칭 전부 성공). 대용량 mp4 1개에서
  ffprobe duration-probe 10s 타임아웃 발생했으나 title 정규화 신호로 매핑 성공.
- **자막 9/9 + 지문 9/9** 산출. 재실행 시 지문 재생성 안 함(멱등성 실증:
  `new=0 fingerprints=0 transcripts=9`).
- **처리량(RTX 2070 8GB, gpu-quantized=large-v3 int8_float16)**: ASR 986s/9영상
  = **평균 ~110s/영상**(범위 8~187s) + 압축해제 ~87s ≈ **18min/파트**.
- **전체 추정**: 2,530영상 × ~110s ≈ **4~7일** 연속 GPU(영상 길이 분포에 따라 변동).

## 7-2. 비-mp4 영상 커버리지 갭 (wmv/mkv 91개)

전수 조사(2026-07-10): **mp4 2,462 + mkv 64 + wmv 27 = 2,553 영상 파일**. tube-scout은
`src_video_dir.glob("*.mp4")`(`takeout_ingest.py:329,513`)로 **mp4만 인식** →
**mkv 64 + wmv 27 = 91개(3.6%)를 조용히 skip**. "모든 영상" 목표엔 미달.

ffmpeg는 wmv/mkv를 이미 읽으므로(파이프라인 유일 병목 = glob 필터), 두 선택지:
- **(A) tube-scout glob 패치**: `glob("*.mp4")` 2곳을 mp4+wmv+mkv로 확장. 근본 해결,
  TDD 필요, 실행 중 파이프라인이 다음 웨이브부터 자동 흡수. 운영자 승인 대상(공유 도구).
- **(B) 91개만 audio-only mp4 트랜스코딩 후 ingest**: 코드 무변경, 비침습.
  `~/tube-scout-data/wmv_mkv_ingest.sh` 준비 완료(미실행 — GPU·DB 경합 때문에 메인
  run 종료 후 실행). 자막·지문은 오디오만 필요하므로 `-vn -c:a aac`로 빠르게 변환,
  title+duration 매핑으로 정상 흡수.

## 7-3. 운영 스크립트 & 실행 소유권

- 메인 mp4 파이프라인: `~/tube-scout-data/wave_ingest.sh` — **tmux 세션 `ingest`**에서
  실행 중. 부착 `tmux attach -t ingest`, 분리 `Ctrl-b d`.
- 비-mp4 후속: `~/tube-scout-data/wmv_mkv_ingest.sh` (메인 run 종료 후 실행).
- **멀티데이 작업은 반드시 tmux(또는 systemd-run)로** — harness 백그라운드 job은
  ~5시간 뒤 강제 종료(exit 144) 확인됨. 멱등이라 데이터 손실은 없으나, 지속 실행엔
  사용자 소유 세션(tmux)이 필요. 중단 시 같은 명령 재실행 = 이어서 진행.

## 8. 리스크·유의사항

- **시간이 최대 제약**: RTX 2070 1장으로 large-v3 ASR ≈ 4~7일 연속. GPU 필수.
  → 반드시 **`tmux`** 안에서 실행(세션·터미널 종료에도 지속). 중단 시 같은 명령
  재실행하면 멱등성으로 이어서 진행.
- **개인정보**: 비공개 강의 + 교수명 PII. 자막이 암호화 SSD(`/home`)에 저장되는 것은
  적절. 원본은 3.6T 창고에 보존.
- **디스크 여유**: SSD 285G는 텍스트 자막·DB에 충분. 작업대 372G는 웨이브 100G에 여유.
