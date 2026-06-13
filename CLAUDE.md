# tube-scout Development Guidelines

Auto-generated from all feature plans. Last updated: 2026-05-24

## Active Technologies
- Python 3.11 + typer, rich, google-api-python-client, google-auth-oauthlib, youtube-transcript-api, pandas, polars, plotly, jinja2, pydantic v2, nbformat, anthropic (new), openai (new), statsmodels (new — ARIMA), prophet (new), transformers + torch (new — KoBERT/KoELECTRA) (002-v2-analytics-expansion)
- JSON (atomic write) + Parquet (polars) — existing pattern preserved (002-v2-analytics-expansion)
- Python 3.11 + typer, rich, google-api-python-client, google-auth-oauthlib, pydantic v2, pyyaml (new), openpyxl (new), plotly, jinja2, Levenshtein (new — for name similarity V-004) (003-multichannel-admin)
- JSON (structured data) + timestamped output directories under `./output/` (003-multichannel-admin)
- Python 3.11 + typer, rich, jinja2, weasyprint, pydantic v2, plotly (static image export) (004-report-filter-pdf-bundle)
- JSON (videos_meta.json), Parquet (retention), HTML (existing reports) (004-report-filter-pdf-bundle)
- Python 3.11 + typer, rich, google-api-python-client, google-auth-oauthlib, youtube-transcript-api, pydantic v2, transformers, torch (005-oauth-ratelimit-gpu)
- JSON (atomic write) + Parquet (polars), checkpoint JSON (005-oauth-ratelimit-gpu)
- Python 3.11 + typer, rich, jinja2, weasyprint (optional), pydantic v2, plotly (006-report-filter-pdf-bundle)
- JSON (videos_meta.json, parsed_titles.json, channel_meta.json) — 기존 수집 데이터 사용 (006-report-filter-pdf-bundle)
- Python 3.11 + typer, rich, google-api-python-client, google-auth-oauthlib, youtube-transcript-api, pydantic v2, sentence-transformers, polars, plotly, jinja2, openpyxl (007-content-reuse-detection)
- SQLite (processing status, comparison results, review status) + Parquet (embeddings) + JSON (captions, metadata) (007-content-reuse-detection)
- Python 3.11 + starlette, uvicorn[standard], itsdangerous, bcrypt, python-multipart, pytest-asyncio, httpx, jinja2 (008-admin-web-ui)
- Python 3.11 (pinned via flake.nix devShell + pyproject.toml). + typer, rich, google-api-python-client, (009-runtime-auth-fix)
- JSON (atomic write) under `~/.config/tube-scout/tokens/` for (009-runtime-auth-fix)
- Python 3.11 (pinned via `flake.nix` devShell + `pyproject.toml`) + typer, rich, pydantic v2, polars, sentence-transformers (spec 007 인계), jinja2, plotly, openpyxl. **신규 0건** — 기존 의존성 surface 안에서 충분. (011-reuse-fullstack-subtitle)
- 기존 spec 007 `02_analyze/content/content_reuse.db`(SQLite) + `embeddings.parquet`(polars) + caption JSON. 신규 테이블 5개 추가, 신규 storage 엔진 도입 없음. (011-reuse-fullstack-subtitle)
- Python 3.11 (pinned via `flake.nix` devShell + `pyproject.toml`) + typer, rich, pydantic v2, polars, jinja2, plotly, weasyprint(optional `pdf`), chromaprint/ffmpeg 재사용. 신규 PyPI: `faster-whisper>=1.0.0` (CTranslate2 backend, int8 양자화, GPU/CPU 분기). 신규 Nix: `cudnn`, `cuda-nvrtc` (faster-whisper GPU 런타임). optional extra `asr`로 분리. (013-takeout-local-asr-reuse)
- SQLite v4 마이그레이션 — `channel_metadata`, `video_metadata` 신규 테이블 + `processing_status` (+`match_confidence`, `caption_source_detail`) + `quality_results` (+`asr_quality_flags` JSON) + `comparison_results` (+`audio_fp_*`, `source_type_pair`) ALTER. JSON(channel_meta, videos_meta) 이중 적재. 임시 WAV는 비영구(통합 모드 즉시 삭제, C-1). (013-takeout-local-asr-reuse)
- Python 3.11 (pinned via `flake.nix` devShell + `pyproject.toml`) + typer, rich, pydantic v2, polars, faster-whisper (≥1.0.0, [asr] optional extra), CTranslate2 4.x, ffmpeg (chromaprint 패키지에 동봉). agenix 환경변수는 OAuth 흐름에서만 선택적 사용. **신규 PyPI 의존성 0건** — 기존 [asr] / [dev] / 기본 surface 안에서 모두 처리. (016-takeout-ingest-rebuild)
- SQLite v4 (스키마 변경 없음 — spec 013 의 channel_metadata + video_metadata + processing_status + quality_results + comparison_results 보존), JSON atomic write (channel_meta.json, videos_meta.json, channels.json, departments.json), 적재 audit CSV (`audit_writer.py` 의 stage `takeout_ingest`). (016-takeout-ingest-rebuild)
- Python 3.11 (pinned via `flake.nix` devShell + `pyproject.toml`) + typer, rich, pydantic v2, polars, faster-whisper (≥1.0.0, `[asr]` optional extra), CTranslate2 4.x, ffmpeg (chromaprint 패키지에 동봉). 신규 PyPI 의존성 0 건 — 기존 `[asr]` / `[dev]` / 기본 surface 안에서 모두 처리. (017-takeout-unified-ingest)
- SQLite v4 (스키마 변경 없음 — spec 013 의 channel_metadata + video_metadata + processing_status + quality_results + comparison_results 보존), JSON atomic write (channel_meta.json, videos_meta.json, channels.json, departments.json, **신규 retry_pending.json**), 감사 CSV (`audit_writer.py` 의 stage `takeout_ingest` + 신규 stage `ingest_orchestrator` / `source_video_cleanup`). (017-takeout-unified-ingest)
- Python 3.11 (pinned via `flake.nix` devShell + `pyproject.toml`). + typer, rich, pydantic v2, polars, faster-whisper (≥1.0.0, `[asr]` optional extra), CTranslate2 4.x, ffmpeg/fpcalc (chromaprint). **신규 PyPI 의존성 0 건** — spec 013/017 의 기존 surface 안에서 완결. (018-ingest-persist-idempotent)
- SQLite v4 (스키마 변경 없음 — `audio_fingerprint`, `processing_status`, `quality_results`, `comparison_results`, `channel_metadata`, `video_metadata` 보존), JSON atomic write (`02_analyze/transcripts/<video_id>.json` 신규 적재 경로, `retry_pending.json` 보존), 감사 CSV (`audit_writer.py` 의 stage `ingest_orchestrator` 보존 + 신규 sub-reason `already_transcribed` / `already_fingerprinted`). (018-ingest-persist-idempotent)
- Python 3.11 (pinned via `flake.nix` devShell + `pyproject.toml`) + Rust 1.75+ edition 2021 (별도 `rust/` workspace — `tube-scout-core` + `tube-scout-reuse`). Python 측 의존성 surface 변경 없음 (typer, rich, pydantic v2, polars, jinja2, plotly 그대로). 신규 Rust crates: `rusqlite`, `rayon`, `serde`/`serde_json`, `clap`, `anyhow`/`thiserror`, `ndarray` + `ndarray-linalg` (openblas-system feature), `parquet`. **신규 Python PyPI 0 건** — Constitution Technology Stack 의 "Other languages out of scope" 조항은 본 spec 에서 *분석 워크로드의 별도 OS 프로세스 격리* 목적으로 위반됨 (Complexity Tracking 에 justification 기록, Constitution amendment 후속 작업). (019-reuse-rust-worker)
- SQLite v5 마이그레이션 — spec 013 의 v4 보존 위에 `reuse_runs`, `reuse_checkpoints` 신규 테이블 + `comparison_results` 컬럼 확장 (`run_id`, `tier1_cosine_score`, `tier1_fp_hamming`, `tier2_evidence_score`, `span_info_json`, `confidence`, `evaluated_at`). 인덱스 3 개 신규. WAL 모드 강제. spec 011 임베딩 Parquet 은 read-only 입력. HTML 리포트 + JSON 부산물 산출 디렉토리 `projects/{job-id}/reuse-department/{alias}/` 신설. (019-reuse-rust-worker)
- Python 3.11 (pinned via `flake.nix` devShell + `pyproject.toml`). Rust 1.75+ 워크스페이스(spec 019 의 `rust/crates/{tube-scout-core, tube-scout-reuse}`)는 그대로 사용하되 *수정 없음* — B-6 boundary 에서 worker binary 무수정 명시. + 기존 surface 변경 없음. typer, rich, pydantic v2, polars, faster-whisper (`[asr]`), sentence-transformers (`[embed]`), jinja2, plotly, openpyxl. **신규 PyPI 0 건** — Q4 의 가상환경 분리는 `uv sync --extra asr` / `uv sync --extra embed` 를 *별도 venv 두 개* 로 운영하는 패턴이라 의존성 surface 자체는 무변경. (020-cross-spec-integration-closure)
- SQLite v5(spec 019 도입, `_schema_version` 권위 채택으로 v5.sql 의 마이그레이션 layer 만 조정 — 스키마 자체 구조는 무변경). JSON atomic write (`departments.json` 권위, `channels.json` 한 release 호환). Parquet (spec 011 임베딩, 권위 위치 baseline `data/<dept>/02_analyze/reuse/embeddings.parquet` 보존). (020-cross-spec-integration-closure)
- Python 3.11.x (CLAUDE.md `requires-python = ">=3.11,<3.12"` 명시 pin, spec 020 `c044711` 에서 도입). bash for `tests/shell/` regression scripts. + typer (CLI framework, multi-name `Option` 또는 hidden deprecated option + callback 패턴 사용). rich (이미 보유). pydantic v2 (registry 모델, 변경 없음). 신규 PyPI 의존성 0 건. (021-cli-vocabulary-consistency)
- 본 spec 은 storage 무변경. registry (`departments.json`/`channels.json`), DB (`content_reuse.db`), Parquet (`embeddings.parquet`), JSON (`videos_meta.json`/`channel_meta.json`) 모두 *그대로 보존*. spec 022 의 후속 작업. (021-cli-vocabulary-consistency)
- Python 3.11.x (CLAUDE.md `requires-python = + typer (CLI framework), rich (terminal UI), (022-runtime-stability-vocab-cleanup)
- SQLite v1 (spec 020 F-2 unified 권위) + 격리 venv Parquet (022-runtime-stability-vocab-cleanup)
- Python 3.11.x (pinned `requires-python = ">=3.11,<3.12"` via `pyproject.toml`, spec 020 c044711) + Rust 1.75+ edition 2021 (`rust/crates/tube-scout-{core,reuse}` workspace, spec 019 권위) (023-reuse-algorithm-trust)
- SQLite v7 마이그레이션 — spec 022 v6 위에 `match_spans` 테이블 활성 (spec 011 권위 data-model.md:128, 406-421 의 `INSERT INTO match_spans` 적재 hook 추가 + `_schema_version` stamp `('spec-023','v1')`). 기존 `comparison_results.span_info_json` 은 *cache 격하* (transitional 보존). JSON atomic write (`reuse_runs.threshold_distribution_json` 등 run-level 메타데이터 surface 신설). Parquet (spec 011 `embeddings.parquet` schema 변경 — *영상 단위 단일 vector* → *영상×chunk 단위 multi-row*). (023-reuse-algorithm-trust)

- Python 3.11 + typer, rich, google-api-python-client, google-auth-oauthlib, youtube-transcript-api, pandas, polars, plotly, jinja2, statsmodels/prophet (001-lecture-video-analytics)

## Project Structure

```text
src/
tests/
```

## Install Profiles (uv extras)

The dependency surface is split so that day-to-day development, CI, and
operator deployments do not pay the cost of the heaviest ML/PDF stacks
unless they are actually used. Defaults stay under ~1 GB on disk and do
not OOM 13 GB dev hosts during pytest collection.

| Profile | Command | Adds |
|---|---|---|
| Lean (default) | `uv sync` | core CLI, auth, collect, report (HTML), web admin |
| Dev | `uv sync --extra dev` | + pytest, pytest-cov, pytest-asyncio, pytest-httpx, ruff |
| Sentiment (local) | `uv sync --extra ml-sentiment` | + transformers, torch (~1 GB) |
| Forecasting | `uv sync --extra ml-forecast` | + statsmodels, prophet (~700 MB, Stan compile) |
| All ML | `uv sync --extra ml` | both ML extras |
| PDF reports | `uv sync --extra pdf` | + weasyprint (cairo/pango) |
| Speech-to-text (local) | `uv sync --extra asr` | + faster-whisper (~1.5 GB int8 quantized weights via huggingface-hub) |
| Caption embeddings | `uv sync --extra embed` | + sentence-transformers, torch (~1 GB; spec 011/019 reuse pipeline) |
| Everything | `uv sync --all-extras` | every extra above |

All heavy imports in `src/` are function-local (lazy) — calling a
sentiment/forecast/PDF code path without the matching extra raises a
clear `ImportError` with the exact `uv sync --extra …` recipe.

## Commands

cd src [ONLY COMMANDS FOR ACTIVE TECHNOLOGIES][ONLY COMMANDS FOR ACTIVE TECHNOLOGIES] pytest [ONLY COMMANDS FOR ACTIVE TECHNOLOGIES][ONLY COMMANDS FOR ACTIVE TECHNOLOGIES] ruff check .

## Code Style

Python 3.11: Follow standard conventions

## Recent Changes
- **0.8.0** (2026-06-13, spec 025 — data lifecycle deletion CLI): `admin purge-video`/`purge-professor`/`retention-sweep`/`cleanup-source` 4 신규 명령 (`--reason` 필수 + tiered 파기 + 보존기한 sweep + 원본 회수), Fernet 백업 암호화 (`storage/backup_crypto.py`, `TUBE_SCOUT_BACKUP_KEY_B64`), append-only deletion-audit CSV, doctor 신규 행 `Backup plaintext residue`, help-surface 등록 게이트. **신규 PyPI 1건** (`cryptography`), SQLite v9 무변경, Rust 무변경.
- **0.7.0** (2026-05-24, spec 024 closure protocol meta — Stream Z addendum to spec 023 closure protocol): `reports/templates/closure-board-template.md` 에 **Operator quickstart gate** 를 4th NON-NEGOTIABLE row 로 영구 적재. 모든 schema-touching wave 또는 review workflow 변경 wave 는 operator quickstart shell automation (`tests/shell/operator-zero-base-spec<NNN>.sh`) PASS 의무 — fresh checkout + fresh `.venv` + 실 GPU 머신 + 실 Takeout archive 기반 6 Phase + 4 SQLite invariant 자동 게이트. spec-kit checklist template (`.specify/templates/checklist-template.md`, gitignored local-only) 에도 destructive re-run + operator quickstart 2 reminder 라인 자동 포함. 본 보강은 spec 022 F12/F13 + spec 023 post-closure 의 *unit test 가 못 잡은* production-blocker 발견 root cause 차단 — closure protocol 가 *직전 wave 의 carry-over 인지 능력* 을 영구 갖추도록.
- **0.7.0** (2026-05-24, spec 023 wave — reuse algorithm trust + report traceability + closure protocol meta): 운영자 nursing 10 영상 acceptance 의 *false positive 폭발 차단* + 페어 상세 페이지 8 surface 추적성 + spec 011 권위 review_status 4-state workflow + 3 NON-NEGOTIABLE closure gate template. (1) **Stream A algorithm trust**: Rust tier2 의 `fingerprint_align_score` 분모 `max_len → min_len` (Evidence 1 fix, R-4), `blend` AND 정책 (single-signal → 0.0, Evidence 2 fix, R-5), Python `reuse_embed` chunk + max-pool encoding (window=256 stride=128, e5-large truncate-loss 차단, R-1), `--min-duration-sec` CLI flag + `filter_short_duration_pairs` 짧은 outlier 자동 skip (sUJbkkYzNGc 등 105s 영상 차단, R-2), `finalize_run_meta` + `apply_dynamic_label` 의 dynamic percentile + cluster collapse warning, Rust `tier1::run_chunked` + `ChunkedEmbeddings` parquet 로더 (parallel API). (2) **Stream B 권위 정합 placeholder**: spec 011 enrichment 컬럼 (i6/i7/i8, reuse_pattern, layer_attribution, baseline_subtracted_length_seconds) NULL placeholder + 운영자 facing "미산출 (spec 024 wave 대기)" 메시지. `reports/spec023-authority-reconciliation.md` 10-item spec 024 인계 list. (3) **Stream C 추적성**: SQLite v7 마이그레이션 (match_spans 활성 + threshold_distribution_json 컬럼 추가, `('spec-023','v1')` stamp), Rust worker `INSERT INTO match_spans` 활성 (transaction atomicity 보존, B-1 boundary 정합), spec 008 admin web UI 페어 상세 페이지 8 section (raw signals + blend + spans + fingerprint align + layer placeholder + narrative + review workflow + export), deterministic Jinja2 narrative (LLM 호출 0), CSV + JSON export endpoint. (4) **Stream C review workflow**: spec 011 권위 review_status 4-state (UNREVIEWED → PENDING → CONFIRMED_DUPLICATE / FALSE_POSITIVE + unreview revert) + phrase_whitelist + baseline_corpus 운영자 등록 path + FR-C-9 visual demotion (admin UI + static HTML report). (5) **Stream D closure protocol**: 3 NON-NEGOTIABLE gate row (Algorithm trust / Operator narrative-acceptance / Destructive re-run) + Scale safety post-closure target + closure board template 영구 갱신 (`reports/templates/closure-board-template.md`) + Stream D self-application + 운영자 zero-base walkthrough automation (`tests/shell/operator-zero-base-spec023.sh`, 4 SQLite invariant 게이트) + doctor 2 신규 행 (`SQLite v7 stamp` + `Embedding chunked schema`, milliseconds 실행). **Cross-spec invariants**: §1-§5 모두 PASS (flake.nix 무변경, 신규 PyPI 0, CUDA 변경 0, ASR/embed code path wrapper 패턴 무변경, 본 wave 가 *격리 embed venv 안에서만* chunked embedding 실행 — `Main venv leak: PASS` 보존). **신규 PyPI 0 건** / **신규 Rust crate 0 건** — Python 측은 기존 surface 안에서 완결, Rust 측은 spec 019 `tube-scout-{core,reuse}` 워크스페이스에 함수 추가만. **pytest Δ** (apples-to-apples `tests/unit tests/integration tests/contract --no-cov`): 마스터 `d9abbc3` 2507 PASS / 58 FAIL → spec 023 HEAD `05d2c16` 2645 PASS / 62 FAIL / 10 skip / 6 xfailed (**+138 PASS** / +4 FAIL — 4 신규 FAIL 은 전부 master 에서 worker binary 부재로 SKIP 되어 있던 `test_reuse_worker_protocol.py` 의 spec 019 era latent 결함이 spec 023 cargo build 가 binary 생성하면서 surface 노출, *spec 023 회귀 아님*). 전체 sweep (adversary 포함): 3421 PASS / 63 FAIL — 추가 1 FAIL (`tests/adversary/test_content_adversary.py::TestConcurrentDBAccess::test_duplicate_comparison_pair`) 도 master 에 *이미* 동일 FAIL (spec 022 F13 의 옛 table-level UNIQUE 제거 결과 — stale test, master 카운트에서 누락되었던 carry-over). **cargo test** `tube-scout-reuse`: 57 PASS / 3 FAIL (3 FAIL 은 *전부* pre-existing `tests/checkpoint_resume.rs` spec 019 era — master 동일). **ruff**: 4 위반 (전부 spec 022 carry-over inventory — admin.py:272 + registry_legacy_migration.py:78/173 + registry_writer.py:270), spec 023 신규 위반 0. **shell**: `bash -n tests/shell/operator-zero-base-spec023.sh` 정상. **70 task 100% closure** (Phase 1-7 통과 — Setup / Foundational / US1 algorithm trust / US2 traceability / US3 review workflow / Closure meta / Polish). *Out of Scope — spec 024 wave 의 main deliverable*: spec 011 enrichment 6 컬럼 채움 (i6 페어 그래프 cluster, i7 pattern match, i8 evidence aggregation) + Layer A/B/C/D *algorithm-time* 적용 + 4-pattern 분류 (`reuse_pattern`) + suspicion_score + grade + 교수 baseline 빼기 + Layer D algorithm-time FALSE_POSITIVE skip + `span_info_json` transitional cache cleanup + `BaselineCorpusSeed.weight` ↔ spec 011 `occurrences` semantic 정합 (총 10 인계 항목, `reports/spec023-authority-reconciliation.md` §3). *Out of Scope (spec 022 carry-over 잔존)*: `cli/admin.py:{570,574,589,596,858,894}` + `cli/collect.py:2543` 의 `.channel_id_env` / `.client_secret_env` / `.api_key_env` legacy access, `pyproject.toml [tool.uv].default-groups = ["asr", "dev"]` 가 main venv 에 faster_whisper leak 유발 가능 (invariant §5 위반 risk, doctor probe 확장 권유), doctor `_check_main_venv_leak` 의 `faster_whisper` / `sentence_transformers` 검사 누락, `main.rs:411` 의 `tier1::run` flat path → `run_chunked` 전환 (production embed 가 chunked Parquet 전체 산출 시점 wire-in 가능). spec 011 권위 enrichment NULL placeholder + match_spans 보존 + transitional `span_info_json` 보존 = *명시된* spec 024 wave 인계.
- 023-reuse-algorithm-trust: Added Python 3.11.x (pinned `requires-python = ">=3.11,<3.12"` via `pyproject.toml`, spec 020 c044711) + Rust 1.75+ edition 2021 (`rust/crates/tube-scout-{core,reuse}` workspace, spec 019 권위)
- **0.7.0** (2026-05-24, spec 024 wave — reuse enrichment + vocab cleanup + closure protocol): spec 011 권위 분석 모델의 *NULL 적재* 결함을 Python 후처리 layer 로 완성 + spec 021/022 carry-over `--channel` deprecation alias 정식 제거 + closure protocol 4th NON-NEGOTIABLE 게이트 영구 적재. **5 stream 통합 wave**. (1) **Stream X enrichment**: spec 011 권위 분석 모델 NULL 적재 완료. Layer A/B/C/D defense (`layer_defense.py`) + 4-pattern 분류 (`pattern_classifier.py::classify_reuse_pattern_v2`) + suspicion_score 0-100 산출 (`reuse_scoring.py::compute_suspicion_score`) + grade {critical,high,moderate,normal} (`map_grade`) + i6/i7/i8 정량 신호 (`match_metrics.py::{compute_i6_longest_contiguous, compute_i7_distribution_dispersion, compute_i8_position_diversity}`) + baseline phrase subtraction (`baseline_yaml_loader.py`). 6 신규 service module + `reuse_orchestrator.py::_apply_enrichment_layer` hook + `get_pair_enrichment` read API. admin web UI 페어 상세 페이지 enrichment 컬럼 (`web/templates/admin/pair_detail.html` — i6/i7/i8/suspicion_score/grade/reuse_pattern/layer_attribution) 노출. (2) **Stream V metrics guide**: `docs/reuse-metrics-guide.md` 한국어 가이드 5 section (i2~i8 정의 + Layer A~D 의미 + suspicion_score 산출식 + grade 임계치 + 페어 해석 walk-through) + `services/reuse_metrics_guide_pdf.py` PDF 변환 service + `reuse metrics-guide` CLI subcommand + HTML 리포트 상단 link 자동 wire-in. (3) **Stream W export**: XLSX 3-sheet (Section A 페어 metadata 10 컬럼 + Section B raw signals + Section C enrichment) + CSV mirror + SQLite VIEW 2개 (`v_pair_analysis_export`, `v_pair_authority`) + auto-export hook + `reuse baseline {add, remove, list}` CRUD CLI subcommand group. (4) **Stream Z closure protocol meta**: `reports/templates/closure-board-template.md` 에 *Operator quickstart gate* 4th NON-NEGOTIABLE row 영구 적재 (spec 025+ 자동 상속) + `tests/shell/operator-zero-base-spec024.sh` 6 phase + 4 SQLite invariant (I1 multi-run / I2 enrichment NULL 0% on 적격 페어 / I3 v9 stamp / I4 view 적재) 자동 게이트 + `.specify/templates/checklist-template.md` *Destructive re-run scenario* sub-requirement 적재 (spec 022 F13 carry-over). (5) **Stream Y vocab cleanup (BREAKING)**: spec 021 의 1-release 약속 이행 — `--channel` deprecation alias 정식 제거 (typer error + "Use `--department` instead" guidance), env var fallback resolver (`env_var_compat.py` — 옛 `TUBE_SCOUT_CHANNEL_ID_<ALIAS>` → 신 `TUBE_SCOUT_DEPARTMENT_<ALIAS>_CHANNEL_ID` + 1 release stderr warning), `channels.json` detection-only (departments.json 단일 권위), main `.venv` lean (`[tool.uv].default-groups = ["asr","dev"]` → `["dev"]`, FR-033 — invariant §5 정합), doctor `_check_main_venv_leak` probe 3-module 확장 (torch + faster_whisper + sentence_transformers), 7 site `.channel_id_env` legacy access cutover (cli/admin.py + cli/collect.py), `docs/migration-channel-to-department.md` 환경변수 rename 가이드 추가. **Cross-spec invariants**: §1-§5 모두 PASS (flake.nix 무변경, CUDA 변경 0, dlopen 없는 markdown 만 추가, ASR/embed wrapper 패턴 무변경, doctor main venv leak probe 강화). **SQLite v9 마이그레이션** — spec 023 v8 위에 enrichment 컬럼 적재 + `('spec-024','v1')` stamp + byte-identical `.v8.bak` backup + 모든 prior stamp 보존. **신규 PyPI 1건** (`markdown>=3.5` in `[pdf]` extra, R-9 budgeted — pure Python dlopen 0). **신규 Rust crate 0건** (B-3 boundary 보존 — `git diff 0242fd8..HEAD -- rust/` = 0 line). **pytest Δ** (final, post-merge + 2 follow-up fix — `uv run pytest tests/unit tests/integration tests/contract --no-cov`): **2816 PASS / 0 FAIL / 12 skip / 6 xfailed / 34 deselected** (277.29s). 초기 Phase 8 sweep (commit `8f11c2d`) = 2777 PASS / 38 FAIL → master merge (commit `cd809ab`, 3 commit 흡수: `6b3554d` rust chunked wire-in + `4812f42` orchestrator alias + `2fe7534` chunked fixtures) 후 37 missing-merge artifact 자동 해소 + 2 follow-up fix (commit `f0e0168`) 후 마지막 1 FAIL 도 해소: (a) **v9 migration schema-drift tolerance** — `migrate_to_v9` 가 source `channel_metadata` 컬럼을 `PRAGMA table_info` 로 introspect 후 dynamic INSERT 생성, minimal fixture schema (channel_id/alias/source/ingested_at only) 도 통과 + production schema (title/country/privacy_status/takeout_root_hint 보유) 무손실; (b) **Layer C test fixture update** — `test_full_pipeline_baseline_subtraction_then_c_demotion` 의 fixture 에 `i7_distribution_dispersion=0.8, i8_position_diversity=0.6` 추가 (spec 024 gradual-evolution gating 정합). master baseline (`0242fd8` ~2507 / 58) 대비 → Δ **+309 PASS / -58 FAIL** (모든 prior failure 해소). 본 wave 자체 신규 RED = **0건**. **cargo test --workspace** (`rust/`): 63 PASS / 3 FAIL (3 FAIL = pre-existing `tests/checkpoint_resume.rs` spec 019 era, master 동일). **ruff**: 0 violations (Phase 8 T069 commit `8f11c2d` 의 15 violations cleanup 후 — `reuse_orchestrator.py` MatchSpan TYPE_CHECKING + `reuse_report.py` E501 + 13 auto-fix). **shell**: `bash -n tests/shell/operator-zero-base-spec024.sh` SYNTAX_OK. **74 task 100% closure** (Phase 1 Setup → Phase 2 Foundational → Phase 3 US1 Stream X → Phase 4 US2 Stream V → Phase 5 US3 Stream W → Phase 6 US4 Stream Z → Phase 7 US5 Stream Y → Phase 8 Polish). *Carry-over (spec 025 인계)*: (1) i3/i4/i5 실 신호 산출 (현재 0.0/0/abs(dur_a-dur_b) placeholders) — segment-level NLP 분석 layer, (2) `video_metadata` schema 컬럼 (week_number/professor_name/course_name 정식 컬럼화 + Takeout ingest 적재 path), (3) v9 view NULL placeholder 컬럼 → raw 산출 path 완성 후 view 단순화, (4) `BaselineCorpusSeed.weight` ↔ spec 011 `occurrences` semantic 정합, (5) `comparison_results.span_info_json` transitional cache column 제거 (v10 cleanup), (6) Layer D *algorithm-time* FALSE_POSITIVE skip 적재 (현재 후처리 demote 만), (7) pre-existing `checkpoint_resume.rs` 3 FAIL spec 019 era cleanup wave (test-side fixtures lack the spec-023 `chunk_index` parquet column; ~~`test_reuse_worker_protocol.py` 4 FAIL~~ — RESOLVED within spec 024, re-verified by the 2026-05-29 CPU audit), (8) `env_var_compat` resolver 의 옛 env var fallback 0.7.1 정식 제거, (9) `channels.json` legacy file 정식 제거 (0.7.1 또는 별 cleanup), ~~(10) branch master merge 의무 — RESOLVED commit `cd809ab`~~, ~~(11) Layer C test fixture stale — RESOLVED commit `f0e0168`~~. 4 NON-NEGOTIABLE 게이트 (Algorithm trust / Operator narrative-acceptance / Destructive re-run / Operator quickstart) 운영자 sign-off 후 master fast-forward + tag `v0.7.0`.
- **0.6.3** (2026-05-23, spec 022 Stream A closure — production-runtime 안정화 wave + operator zero-base walkthrough carry-over): zero-base walkthrough (spec 021 `reports/spec021-zero-base-walkthrough.md`) 가 노출한 ZB-1 (PyTorch C10 KINETO CPU backend crash, RTX 3060 Laptop / RTX 4070 Ti 운영자 머신 reproducible) + ZB-2 (`reuse_runs` 부재 schema migration gap) 두 production-runtime 차단 결함을 surgical fix + 자동 검증 surface 확장. (1) **ZB-1**: `cli/content.py::embed` 의 격리 venv subprocess 호출에 `KINETO_DISABLE_CPU_BACKEND=1` 환경변수 inject — Embed venv 9.3s 모델 load PASS 실측. (2) **ZB-2**: `storage/content_db.py::ensure_schema` 가 v4 stamp INSERT OR IGNORE 1회 + `cli/reuse.py::status/analyze/rebuild` entry 에 `migrate_to_v5` idempotent 호출 + `MigrationPreconditionError`/`OperationalError`/empty-runs 3 graceful path (exit 0 + raw traceback 노출 0). (3) **FR-004 격리 venv atomic 재생성**: `services/isolated_venv.py` 에 `_venv_lock` filelock + `_atomic_resync` tmp→swap→.prev 패턴 — 중간 fail 시 원본 venv 보존. (4) **doctor heavy-path probe** 2 신규 행: ASR venv 의 `WhisperModel('tiny')` load + Embed venv 의 `SentenceTransformer('all-MiniLM-L6-v2')` load 를 subprocess + timeout=10s 로 직접 검증 (FR-006 자동 게이트 확장). (5) **FR-005 carry-over 48 RED 분류**: spec 020 phase 8 G1 carry-over 의 48 test 를 모두 (B) test-side stale 로 분류 (A=0/B=48/C=0) + 9 commit 가족별 (F1 `tube-scout` subprocess PATH / F2 spec 020 alias·channel_id pattern / F3 `TUBE_SCOUT_CONFIG_DIR` isolation / F4 admin `--channel-id` 누락 / F5 unified registry pre-seed / F6 `STAGE_FIELDNAMES.reuse_analyze` / F7 `transcribe_via_isolated_venv` patch / F8 `sys.modules` cleanup / F9 conftest 단일 권위) 일괄 GREEN 전환. **production gap F4 추가 발견 (escalated)**: `web/repo/departments_repo.py::_load_from_disk` 가 spec 008 `Department` (registered_at) ↔ spec 020 `DepartmentEntry` (created_at/channel_id/secret_env_var) 두 schema 불일치로 web dropdown 차단 — read-boundary adapter (`_adapt_row`) 적재로 closure. **신규 PyPI 0 건**. pytest Δ: base `fbbdbcb` 3243 PASS / 48 FAIL → HEAD 3293 PASS / 0 FAIL / 9 xfailed (+50 GREEN, -48 RED). **Operator zero-base walkthrough carry-over (F10/F11/F12, 본 closure 의 *근본 정직성* 강화)**: closure 직후 운영자 실 GPU + 실 Takeout archive 검증 단계에서 *unit/mock test 가 못 잡은* A-category production-blocker 3건 발견 + closure. (F10) `tests/integration/test_zero_base_simulation.py::TestStepInvocation::test_step_commands_match_quickstart_byte_for_byte` 의 expected argv 가 `scripts/integration-gate.sh:225` 의 `--takeout-dir takeouts/<dept>/` default 와 drift — 옛 `--ignore` 옵션으로 baseline 누락된 49 번째 carry-over, 1 commit test 갱신. (F11) `services/isolated_venv.py::invoke_wrapper` 가 `["uv", "run", "--project", _REPO_ROOT, "--python", venv_python, "-m", module]` 형태로 호출 → `uv run --project` 가 main `.venv` 활성화 → wrapper 안 `import sentence_transformers` ImportError → user-facing "sentence-transformers required" 메시지. spec 011 era design 결함이 test 자물쇠 (`cmd[0] == "uv"`) 로 보호되어 후속 wave 들이 위에 build. fix: cmd 패턴 `[venv_python, "-m", module]` 직접 호출 (doctor heavy-path probe 와 동일). 1 src commit. (F12) Rust worker 가 spec 019 컬럼만 `INSERT INTO comparison_results (video_a_id, video_b_id, tier1_*, ...)` → spec 011/020 의 NOT NULL constraint (source_video_id/target_video_id/i1_hash_match/created_at/matching_mode) fail. root cause = spec 020 `_schema_version` 권위 통합 시 *spec 011 + spec 019 컬럼 모두 보존* + Rust worker 가 한쪽만 채움. fix: `rust/crates/tube-scout-core/src/db.rs::INSERT_COMPARISON_RESULT` SQL 의 placeholder mirror (`?2`/`?3` → 양쪽 컬럼, `?9` → evaluated_at/created_at) + `i1_hash_match=0`/`matching_mode='M-default'` 리터럴 default. **Cross-Spec Boundary B-3 amendment 명시** (Rust 1 commit, worker 알고리즘 무변경 — persistence 호환 layer 만 widening). 운영자 실측 검증: `uv run tube-scout reuse analyze --department nursing` PASS — tier1 45/45 + tier2 45/45 (19s), 18 high + 27 medium + 0 low confidence, HTML report 적재. spec 020 closure protocol 의 *Rust worker end-to-end 검증 missing* 이 본 발견의 메타 root cause — spec 023 closure protocol 의 *operator quickstart 게이트 의무화* 권유. **신규 PyPI 0 건**. pytest 운영자 권위 환경 (uv run pytest, --ignore 옵션 없이): base `fbbdbcb` 3251 PASS / 49 FAIL → HEAD `cbb57ea` 3362 PASS / 0 FAIL / 9 xfailed (+111 GREEN, -49 RED). **F13 추가 carry-over closure (post-F12 운영자 `--force` 재실행 검증, *진짜 완전 closure*)**: F12 fix 후 운영자 `uv run tube-scout reuse analyze --department nursing --force` *재실행* 시 `status='failed' reason='unknown_exit'` 추가 발견. root cause = `comparison_results` 에 *spec 011 era table-level UNIQUE* (`source_video_id, target_video_id`) 와 *spec 019 era partial unique index* (`run_id, video_a_id, video_b_id`) 가 *동시 존재*. Rust worker 의 `ON CONFLICT(run_id, video_a_id, video_b_id) DO UPDATE` 가 *신 unique 만* catch — 같은 페어의 두 번째 run INSERT 가 옛 UNIQUE collision → unhandled → status='failed'. 첫 PASS run 이 작동했던 이유 = fresh DB. fix (Phase 7, 4 commit): (1) 신규 `src/tube_scout/storage/migrations/v6.sql` (rename-copy-drop 패턴, 43 column byte-identical 보존, 7 index 재생성, `PRAGMA foreign_keys OFF/ON` boundary, `_schema_version` IF NOT EXISTS 가드). (2) 신규 `migrate.py::migrate_to_v6` runner — *boundary contract*: idempotent (`SELECT 1 FROM _schema_version WHERE spec='spec-022' AND version='v1'`, `OperationalError` narrow catch) + 부재한 `_schema_version` 관용 + `.v5.bak` byte-identical backup (`shutil.copy2`). (3) `cli/reuse.py::{analyze, status}` 2 entry 에 `migrate_to_v6` idempotent 호출 (`rebuild` 은 `analyze` 위임으로 자동 상속). (4) `content_db.py::_SCHEMA_SQL` 의 옛 UNIQUE line 제거 (fresh DB 보호). (5) 8 unit test (`test_v6_migration.py`, TDD RED → GREEN, 그 중 critical regression test `test_migrate_v6_allows_same_pair_different_runs`). **spec name 결정**: hand-off plan 초안의 `('spec-019', 'v6')` stamp 는 `_schema_version` 의 single-col `spec TEXT PRIMARY KEY` 와 PK 충돌 → silent ignore 위험. 대신 **`('spec-022', 'v1')`** 사용 — spec 022 의 schema migration 임을 의미적으로 명시 + PK 충돌 회피. 운영자 재검증: `reuse analyze --force` PASS (status='success', tier1 45/45 + tier2 45/45, 18 high + 27 medium) + `SELECT COUNT(*), COUNT(DISTINCT run_id) FROM comparison_results` → `90 | 2` (multi-run 정합) + `grep "UNIQUE(source_video_id"` post-fix = 0 + `_schema_version` 의 `spec-022 v1` row 적재. **메타 carry-over (spec 023 closure protocol 보강 sub-requirement)**: F13 은 *재실행 시점* 의 collision 이라 *재현 자체가 단방향 state-dependent* — unit + adversary mock test 의 한계. closure protocol 의 *operator quickstart 게이트 의무화* (이전 F12 발견 시점 권유) 의 *추가 sub-requirement*: **destructive re-run scenario 도 포함 의무**. pytest Δ (HEAD `4e2ea0e`): unit `1710 PASS / 0 FAIL / 3 xfailed`. **신규 PyPI 0 건**. spec 022 Stream A *진짜 완전 closure* — master fast-forward + tag v0.6.3 ready. *Out of Scope — spec 023 wave 의 main deliverable*: **spec 011 분석 모델 완전 구현** (학과 운영자 facing 의 진짜 가치 — I-2~I-8 정량 신호 + 4-pattern 분류 + Layer A/B/C/D defense + suspicion_score + grade + 교수 baseline 빼기). 현재 `comparison_results` 의 spec 011 enrichment 컬럼 NULL — Python 후처리 layer (Rust worker raw 4-tier + caption JSON + audio_fp BLOB → spec 011 컬럼 enrichment) 권장 path. *Out of Scope (spec 023 추가 carry-over)*: `cli/admin.py:{570,574,589,596,858,894}` + `cli/collect.py:2543` 의 `.channel_id_env` / `.client_secret_env` / `.api_key_env` legacy access (spec 020 cutover 후 stale), Stream B (FR-006~FR-011 vocab cleanup wave, 0.7.0 MINOR), `pyproject.toml:125-131` `[tool.uv].default-groups = ["asr", "dev"]` 가 main venv 에 faster_whisper leak 유발 (invariant §5 위반, F11 fix 후 dead-leak 상태), doctor `_check_main_venv_leak` probe 가 `torch` 만 검사 — `faster_whisper`/`sentence_transformers` 누락.
- **0.6.2** (2026-05-23, spec 021 closure — CLI 어휘 일관성 wave): 학과 alias 를 받는 모든 CLI 명령의 `--channel` → `--department` rename + 0.6.2 한 release 동안 `--channel` deprecation alias 보존 (`(deprecated, removed in 0.7.0)` 마커 + stderr 한 줄 warning, `TUBE_SCOUT_NO_DEPRECATION_WARN=1` / `--quiet` suppress). `--channel-id` (YouTube channel ID) disambiguation — 5 surface (CLI help / env var help / OAuth 에러 / `tube-scout doctor` / quickstart + README) 에 단일 영문 표준 문구 `"YouTube channel ID (not a department alias)"` 를 byte-identical 로 적용 (FR-006/FR-007). FR-008 자동 정합 게이트 `tests/contract/test_cli_help_surface_consistency.py` 신설 — `scripts/*.sh` + `specs/*/quickstart.md` 안의 실행 가능 명령 라인 ↔ production `--help` 표면 정합을 머지 시점에 영구 차단, `<!-- speckit:deprecated-example -->` 마커로 옛 예시 보호. `docs/migration-channel-to-department.md` 1 페이지 산출 (옛↔새 명령 대응표 + 0.7.0 제거 일정 + 외부 자동화 점검 체크리스트). **신규 PyPI 0 건** — 기존 typer / rich / pydantic v2 surface 안에서 완결. *Out of Scope (spec 022 후보)*: DB 컬럼 `channel_id` rename, 환경변수 `TUBE_SCOUT_CHANNEL_ID_<ALIAS>` 변수명 rename, `channels.json` legacy registry 정식 제거, `--channel` deprecation alias 의 0.7.0 정식 제거.


<!-- MANUAL ADDITIONS START -->

## Consistency Invariants

Hard rules that fixes touching one of these files must honor (audit v3
2026-05-17 incident — the GPU runtime broke for a week because a
flake.nix update did not flow through to LD_LIBRARY_PATH / dlopen).

1. **flake.nix devShell variants must stay parity.** When you add or
   remove a CUDA / system library used by faster-whisper / WeasyPrint /
   chromaprint:
   - Update `commonBuildInputs` (CPU-safe) or `gpuLibPath`
     (GPU / unfree) — NOT one shell at a time.
   - Mirror the path in `shellHook` `LD_LIBRARY_PATH_BASE` /
     `gpuLibPathString`.
   - Re-enter every active shell (`direnv reload` or `nix develop`) so
     the change actually applies. `nix flake check` does not verify
     dlopen behavior.
   - Verify with: `echo $LD_LIBRARY_PATH | tr : '\n' | grep cuda` and
     `tube-scout doctor` (audit v3 F-12).

2. **pyproject.toml extras must pair with flake.nix.** When a new
   heavy runtime dependency lands in
   `[project.optional-dependencies].asr / .pdf / .ml-*`, check whether
   it dlopens a system library:
   - If yes, add the matching nixpkgs package to flake.nix in the same
     PR. Otherwise direnv users will hit an opaque RuntimeError on
     first call.
   - Run `uv lock` and commit the updated `uv.lock` together with the
     `pyproject.toml` edit.

3. **cudaPackages multi-output trap.** `cudaPackages.{cudnn,
   cuda_nvrtc, libcublas}` are multi-output derivations whose default
   `out` holds only `LICENSE` + `nix-support/`; the real `.so` files
   live in the `.lib` output. `cuda_cudart` currently keeps a
   conventional `out` shape, but nixpkgs may split it in any release.
   When adding a CUDA derivation to `flake.nix` `gpuLibPath`:
   - Always use the `(p.lib or p)` fallback pattern — never bare
     `cudaPackages.foo`. This is what saved F-1 (audit v3, 2026-05-17)
     from recurring.
   - Verify in a fresh `nix develop .#gpu` shell that the target `.so`
     actually resolves (use the snippet in the `flake.nix` `gpuLibPath`
     comment, or `tube-scout doctor` which now performs file-existence
     checks on each `LD_LIBRARY_PATH` entry — F-12 follow-up).
   - A green `nix flake check` does NOT cover this; it only validates
     evaluation, not dlopen.

4. **§11 Self-Check additions for tube-scout PRs**:
   - [ ] If this PR edited `flake.nix`, did I verify every devShell
         variant (default + gpu) builds (`nix flake check`) and that
         the GPU shell still resolves CUDA libs (per §3 above)?
   - [ ] If this PR added a Python dependency that dlopens a system
         library, did I update flake.nix in the same PR?
   - [ ] If this PR added a `cudaPackages.*` entry to `gpuLibPath`,
         did I use the `(p.lib or p)` fallback (§3)?
   - [ ] If this PR touched ASR or embedding code paths, did I confirm
         `tube-scout doctor` still reports `Main venv leak: PASS`
         (per §5 below)?

5. **Main `.venv` MUST NOT carry torch / faster-whisper /
   sentence-transformers** (spec 020 F-3, audit 2026-05-21).
   ASR and embed workloads are isolated to dedicated subprocess venvs at
   `~/.cache/tube-scout/venvs/asr` and `~/.cache/tube-scout/venvs/embed`.
   Installing those packages into the main project `.venv` (e.g.
   accidental `uv sync --extra asr` on the repo root, or a CI matrix
   that collapses extras into a single environment) **silently bypasses
   the subprocess wrappers** and reintroduces the GPU memory contention
   that motivated F-3.
   - The `_check_main_venv_leak` probe in `tube-scout doctor` is the
     authoritative check (T057 / spec 020 Phase 8). PASS = `torch`
     absent from main `.venv`.
   - The contract is **main `.venv` lean**, not "torch globally
     forbidden" — the isolated cache venvs SHOULD have torch.
   - If a leak is detected, the recovery is operator-side:
     `rm -rf .venv && uv sync` (lean reinstall, no extras). Source
     code must never be modified to "tolerate" a leaked main venv.
   - This invariant DOES NOT apply to ml-sentiment / ml-forecast extras
     when they are explicitly opted into for a developer's own venv —
     production deployments rely on the lean default surface.

<!-- MANUAL ADDITIONS END -->

<!-- SPECKIT START -->
For additional context about technologies to be used, project structure,
shell commands, and other important information, read the current plan:
`specs/025-data-lifecycle-deletion/plan.md` (데이터 삭제·보존 CLI — purge-video/
purge-professor/retention-sweep/cleanup-source + 백업 Fernet 암호화; SQLite v9 무변경,
신규 PyPI 1건 `cryptography`, flake.nix 변경 0, Rust 변경 0).
<!-- SPECKIT END -->
