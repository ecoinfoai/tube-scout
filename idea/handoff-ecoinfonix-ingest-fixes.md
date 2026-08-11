# Handoff — tube-scout ingest 결함 3건 (코드 보완 인계)

- **작성일**: 2026-07-21
- **인계 대상**: `ecoinfonix` (코드 수정 실시 환경)
- **발견 맥락**: nursing 학과 Google Takeout 대량 ingest (249 파트 / 2,462 mp4 → 자막 2,424 + 지문 2,423 산출) 운영 중 노출된 3건.
- **원칙**: 모든 수정은 CLAUDE.md §4 TDD 의무 — **RED(실패 테스트) → GREEN(최소 구현) → REFACTOR**. 공유 도구 코드이므로 회귀 테스트 필수.

---

## 요약 (우선순위 순)

| # | 문제 | 심각도 | 유형 | 코드 위치 |
|---|---|---|---|---|
| P1 | wmv/mkv 영상이 **조용히 누락** (`glob("*.mp4")`) | 높음 (데이터 손실) | 기능 결함 | `services/takeout_ingest.py:329, 513` |
| P2 | 깨진 원본에 대한 **관대한 디코딩 fallback 부재** + 결정적 실패의 무의미 5회 재시도 | 중간 | 견고성 | `services/audio_extract.py:43`, `services/unified_ingest.py:392`, `services/retry_manifest.py:453` |
| P3 | `doctor`가 GPU **실제 dlopen 미검증** → `.#gpu` 밖 실행 시 **자막 0건 silent 실패** | 높음 (운영 함정) | 관측성 | `cli/doctor.py:300`, ingest entrypoint |

---

## P1 — wmv/mkv 영상 무단 누락

### 증상
Takeout 아카이브의 91개 비-mp4 영상(27 wmv + 64 mkv)이 ingest 대상에서 **경고 없이 제외**됨. 로그·retry 큐 어디에도 흔적이 남지 않아, 커버리지 리포트를 별도로 돌리기 전까지 손실이 보이지 않았음.

### 근본 원인
Takeout 작업 디렉토리 구성과 evidence-score 매핑이 **둘 다 `*.mp4` 확장자로 하드코딩**되어 있음.

```python
# src/tube_scout/services/takeout_ingest.py:329  (작업 디렉토리 링크 구성)
for mp4 in src_video_dir.glob("*.mp4"):

# src/tube_scout/services/takeout_ingest.py:513  (evidence-score 매핑)
for mp4 in sorted(src_video_dir.glob("*.mp4")):
```

두 지점 모두 `.mp4`만 순회 → 다른 컨테이너는 애초에 후보에도 오르지 않음. 하류(unified_ingest)는 이미 WAV로 변환해 처리하므로 컨테이너 종류와 무관하지만, **입구에서 걸러지는 것이 문제**.

### 재현
간호학과 Takeout `동영상/` 디렉토리에 `*.wmv`, `*.mkv` 파일이 존재하는 파트를 ingest → 해당 파일은 `videos_meta.json`·transcript·`audio_fingerprint` 어디에도 나타나지 않고, retry_pending에도 없음(silent).

### 영향
- 데이터 손실 91건 (전체 ~3.5%). "누락 없이" 요구사항과 정면 충돌.
- 현재는 외부 트랜스코딩 스크립트(`~/tube-scout-data/wmv_mkv_ingest.sh`, 오디오-only mp4 변환 후 재-ingest)로 **운영상 우회** 중이나, 이는 임시방편. 근본 수정은 tube-scout 자체가 비-mp4를 인지하는 것.

### 해결안
확장자 화이트리스트를 도입해 지원 컨테이너를 모두 순회.

```python
# 제안: 모듈 상수
_VIDEO_EXTS = (".mp4", ".mkv", ".wmv", ".mov", ".m4v", ".webm", ".avi")

def _iter_video_files(d: Path) -> Iterator[Path]:
    return (p for p in sorted(d.iterdir())
            if p.is_file() and p.suffix.lower() in _VIDEO_EXTS)
```

- `:329`, `:513`의 `glob("*.mp4")`를 `_iter_video_files(src_video_dir)`로 치환.
- **주의**: 하류에서 변수·필드명 `mp4`, `mp4_filename`, `dest`(=`video_dir / mp4.name`)이 확장자 무관하게 흘러가는지 확인. `WavLifecycle`은 `video_id.wav`를 쓰므로 입력 컨테이너와 독립 → 안전. evidence-score `decide_mapping`은 `_normalize_for_match`가 확장자를 무시하므로 매핑도 안전.
- ffmpeg는 wmv/mkv를 직접 디코드 가능 → `extract_wav_16k_mono`가 그대로 처리. 별도 트랜스코딩 단계 불필요.

### TDD
1. **RED**: `동영상/` 디렉토리에 `sample.mkv` + `sample.wmv` fixture를 두고 `link_takeout_work_dir`(또는 해당 함수)이 두 파일을 작업 디렉토리에 링크/복사하는지 단언 → 현재 실패.
2. **RED**: `ingest_takeout`의 evidence-score 단계가 mkv/wmv를 video_id에 매핑하는지 단언.
3. **GREEN**: `_iter_video_files` 도입.
4. **회귀**: 기존 mp4-only fixture 테스트가 계속 통과하는지 확인.

---

## P2 — 깨진 원본 처리: 관대한 디코딩 부재 + 무의미 재시도

### 증상
원본이 손상된 3개 영상이 `audio_decode_failed: ffmpeg failed (exit 234)`로 실패:

| video_id | 실패 단계 | 제목 |
|---|---|---|
| `_ZbPcrcbJSA` | asr + fingerprint | 14-1.김현태_미술로키우는감수성_2주차 |
| `KoL8LzDPqS8` | asr + fingerprint | 10-1.마홍일_글로벌영어_11주차 |
| `RF-3mYejams` | fingerprint만 | 1-2.정광석_해부학_2주차 (자막은 성공) |

`RF-3mYejams`는 자막 추출은 되었는데 지문만 실패 → 자막(2,424) vs 지문(2,423) 1건 차이의 원인.

### 근본 원인 (두 갈래)
**(a) 관대한 디코딩 없음.** `extract_wav_16k_mono`의 ffmpeg 명령은 엄격 모드:

```python
# src/tube_scout/services/audio_extract.py:43-56
cmd = ["ffmpeg", "-y", "-i", str(mp4_path), "-vn", "-ac", "1",
       "-ar", str(sample_rate), "-c:a", codec, str(wav_path)]
# returncode != 0 → RuntimeError (부분 복구 시도 없음)
```

`-err_detect ignore_err` 등 에러 허용 옵션이 없어, **부분 손상 파일도 전량 폐기**. 상당수 "부분 손상"은 읽히는 구간까지라도 살릴 수 있음.

**(b) 결정적 실패를 5회 무의미 재시도.** `select_retry_targets(max_attempts=5)` (`retry_manifest.py:453, 479`)는 attempt_count가 5 미만이면 재시도. 그런데 `audio_decode_failed`는 **원본이 안 바뀌는 한 결정적(deterministic)** — 5회 반복해도 같은 실패. GPU 시간·I/O 낭비.

### 영향
- 완전 복구 가능한 부분손상 파일도 손실될 수 있음.
- 결정적 실패에 재시도 예산 소모.

### 해결안
**(a) 관대한 디코딩 fallback** — 엄격 시도 실패 시 1회 재시도:

```python
# extract_wav_16k_mono: returncode != 0 이면 관대 모드 재시도
lenient = ["ffmpeg", "-y", "-err_detect", "ignore_err", "-fflags", "+discardcorrupt",
           "-i", str(mp4_path), "-vn", "-ac", "1", "-ar", str(sample_rate),
           "-c:a", codec, str(wav_path)]
```

성공 시 부분 WAV 산출 → `asr_quality_flags`에 `partial_decode` 마커 기록(품질 추적성). 여전히 실패면 기존대로 `RuntimeError`.

**(b) 실패 분류** — `audio_decode_failed`처럼 **결정적** 실패는 `max_attempts=1`로 취급하거나 별도 `permanent_failures` 버킷으로 분리. transient(네트워크·일시적 자원)만 5회 재시도. `FailureEntry`에 `failure_class: Literal["transient", "deterministic"]` 필드 추가 후 `select_retry_targets`가 이를 존중.

### 근본 복구(코드 밖)
이 영상들은 **운영자 소유 채널(간호학과)의 영상**이므로, 아카이브 복사본이 깨졌어도 YouTube Studio 원본이 살아있을 가능성 높음 → 개별 재-Takeout이 확정적 해법. 코드 수정과 별개 트랙.

### TDD
1. **RED**: 손상 mp4 fixture(헤더만 온전, payload 절단)로 `extract_wav_16k_mono`가 부분 WAV를 산출하는지 단언 → 현재 `RuntimeError`.
2. **RED**: `failure_class="deterministic"` 엔트리가 `select_retry_targets`에서 1회 후 제외되는지 단언.
3. **GREEN**: 관대 fallback + 분류 필드 구현.

---

## P3 — doctor GPU false-PASS: `.#gpu` 밖 실행 시 자막 0건 silent

### 증상 (운영 중 실제 발생)
초기 파일럿이 **지문은 정상인데 자막 0건**으로 나옴. 원인: 기본 nix devShell에는 CUDA 라이브러리가 `LD_LIBRARY_PATH`에 없어 faster-whisper가 `libcublas.so.12`를 dlopen 못 함 → ASR 전량 실패. 반면 chromaprint 지문은 CUDA 불필요 → 성공. **한쪽만 조용히 실패**해서 오래 눈치채기 어려웠음. (CLAUDE.md Consistency Invariant §1 / audit v3 F-1 부류.)

### 근본 원인 (두 갈래)
**(a) doctor의 GPU 검증이 dlopen까지 안 감.** `_check_asr_venv_gpu` (`doctor.py:300`)는:

```python
# ctranslate2.get_cuda_device_count() > 0 이면 PASS
```

이는 **device 열거만** 확인 — 실제 cuBLAS 커널을 dlopen하는지는 검증 안 함. 그래서 `.#gpu` 밖에서도 "ASR venv GPU PASS"가 뜨는 **false-PASS**. 실제 예측 지표는 `LD_LIBRARY_PATH (CUDA)` 행(`doctor.py:105`, `.so` 파일 존재까지 검사)인데, 이건 WARN이라 눈에 덜 띔.

**(b) ingest 자체에 preflight 부재.** `collect ingest`가 CUDA 라이브러리 부재 상태에서도 그냥 시작 → ASR만 줄줄이 실패하고 지문만 쌓임. 시작 시점에 "CUDA 미해결, `.#gpu`에서 실행하라"고 막거나 경고하지 않음.

### 영향
운영 함정. `.#gpu`를 잊고 실행하면 며칠치 작업이 자막 없이 진행될 수 있음. 실제로 이번에 파일럿에서 걸러냈기에 망정.

### 해결안
**(a) doctor 실 dlopen 프로브.** `_check_asr_venv_gpu`가 device count에 더해 `WhisperModel("tiny", device="cuda", compute_type="int8")`를 subprocess+timeout으로 **실제 로드** 시도. 성공해야 PASS. 실패 시 `.#gpu` 안내 문구 포함 FAIL. (이미 heavy-path probe 패턴이 존재 — spec 022, `doctor.py`의 ASR/Embed venv 모델 로드 probe와 동일 방식 확장.)

**(b) ingest preflight 게이트.** `collect ingest` 진입부에서 `preset`이 GPU 계열이면 `_check_ld_library_path()` 결과가 PASS인지 확인. 미충족이면 **명확한 영문 에러로 조기 중단**(fail-fast at boundary, CLAUDE.md §4):

```
CUDA libraries not resolvable (libcublas.so.12 not found on LD_LIBRARY_PATH).
Run inside the GPU devShell:  nix develop .#gpu --command uv run tube-scout collect ingest ...
Or use --preset cpu to force CPU ASR.
```

`--preset cpu` 명시 시엔 게이트 건너뜀.

### TDD
1. **RED**: `LD_LIBRARY_PATH`에 CUDA 경로 없는 환경에서 GPU preset ingest가 조기 `SystemExit`/명확한 에러를 내는지 단언 → 현재 그냥 진행.
2. **RED**: doctor GPU probe가 dlopen 실패를 FAIL로 보고하는지 (mock 또는 라이브러리 부재 환경) 단언.
3. **GREEN**: preflight 게이트 + doctor probe 확장.

---

## 현재 데이터 상태 (근거)

- 메인 mp4 run: **249/249 파트 완료** (2026-07-17 종료, systemd service exit 0 정상).
- 산출: 자막 **2,424** / 지문 **2,423** / `video_metadata` 총 **2,554**.
- retry 큐: **3건** (P2의 세 영상).
- 미채움 갭 = 2,554 − 2,424 = 130 ≈ (P1의 91 비-mp4) + (P2의 3 손상) + (소스 없는 메타-only 행). P1·P2 수정 후 커버리지 리포트로 정밀 확정 예정.
- 저장 위치: 자막 `~/tube-scout-data/data/nursing/02_analyze/transcripts/*.json`, 지문·DB `~/tube-scout-data/data/content_reuse.db`.

## 권장 처리 순서

1. **P1** (데이터 손실 직결) — 확장자 화이트리스트. 이후 91개를 정식 경로로 재-ingest → 임시 트랜스코딩 스크립트 폐기.
2. **P3** (운영 함정 차단) — preflight 게이트 + doctor 실 probe. 이후 실행 실수 원천 차단.
3. **P2** (견고성) — 관대 디코딩 + 실패 분류. 손상 3건 중 부분복구 가능분 회수.
4. 잔여 손상분은 YouTube Studio 원본 재-Takeout(코드 외 트랙).

## 관련 파일 인덱스

- `src/tube_scout/services/takeout_ingest.py` — P1 (`:329`, `:513`)
- `src/tube_scout/services/audio_extract.py` — P2-a (`:43` ffmpeg 명령)
- `src/tube_scout/services/unified_ingest.py` — P2 실패 처리 (`:392`)
- `src/tube_scout/services/retry_manifest.py` — P2-b 재시도 정책 (`:453`, `:479`)
- `src/tube_scout/cli/doctor.py` — P3-a (`:105` LD 검사, `:300` ASR GPU probe)
- `docs/nursing_pipeline.md` — 운영 워크플로우 전체 맥락
