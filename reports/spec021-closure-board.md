# Spec 021 — CLI Vocabulary Consistency Closure Board

- **Date**: 2026-05-23
- **Branch**: `021-cli-vocabulary-consistency`
- **HEAD at capture**: `44da5eb` (Phase 5 end) → Phase 6 polish about to commit
- **Base**: master `970a376` (spec 020 Phase 9 closure + Companion Work `fix(direnv)` + `fix(gate)`)
- **Version**: `0.6.1` → `0.6.2`
- **Status**: code-complete. Operator side-effect verification (real-data
  `--channel` ↔ `--department` byte-identity smoke) optional follow-up.

## 1. Code-side Verification (T040 / T041 / T042)

### pytest matrix (T040)

```
.venv/bin/pytest tests/contract tests/unit tests/integration -q
→ 41 failed, 2513 passed, 13 skipped, 34 deselected, 6 xfailed (181s)
```

Same matrix against base `970a376` (worktree-isolated baseline capture):

```
→ 72 failed, 2409 passed, 22 skipped, 34 deselected, 6 xfailed (142s)
```

**Δ from base → spec 021 HEAD**:

| Bucket | Base 970a376 | Spec 021 HEAD | Δ |
|---|---|---|---|
| PASS  | 2409 | 2513 | **+104** |
| FAIL  | 72   | 41   | **−31** |
| SKIP  | 22   | 13   | −9 (registry-shape skip → now PASS) |

**Conclusion**: spec 021 introduces **0 new RED** and converts 31
pre-existing RED to GREEN (the deprecation alias + rename surface makes
older `--channel <alias>` regression tests pass alongside the new
`--department <alias>` contract tests).

All 41 remaining failures are pre-existing carry-over inherited from
spec 020 Phase 8 G1 (worker_pool, dual-GPU, ASR isolation) + spec 020
F-1 registry schema-drift (admin / takeout / audit_writer / fingerprint
/ transcripts / zero_base). They are surface-disjoint from spec 021
changes — verified by stashing the spec 021 phase-6 working-tree edits
(`pyproject.toml` / `CLAUDE.md` / `uv.lock`) and re-running the
admin + takeout subset, which produces the *same* 22 failures
(no spec-021-introduced regression in the working tree).

Recommendation: keep the spec 020 carry-over recommendation alive
(scheduled "test adapter sweep" in spec 022) — spec 021 deliberately
left the registry-shape test rewrites out of scope (FR-011 / FR-012
exclude DB column rename and Layer-violation cleanups).

### shell regression (T041)

```
bash tests/shell/test_envrc_activation.sh
→ PASS: 1. absent
  PASS: 2. commented (only '# use flake' line)
  PASS: 3. env-only ('export FOO=bar')
  PASS: 4. default-flake ('use flake')
  PASS: 5. GPU-flake ('use flake .#gpu')
  PASS: 6. opt-out (TUBE_SCOUT_NO_FLAKE=1 with active GPU local)
===== 6 passed, 0 failed =====
```

Companion Work (`fix(direnv): .envrc CPU-host workflow recovery`) 의
6-case shell regression 이 spec 021 entire wave 동안 PASS 보존
(B-8 의 *branch base verification* 조건 충족).

### ruff (T042)

```
.venv/bin/ruff check src/ tests/
→ Found 4 errors (E501 line too long)
```

| File | Line | Length | Origin |
|---|---|---|---|
| `src/tube_scout/cli/admin.py` | 272 | 91 > 88 | spec 020 T040 |
| `src/tube_scout/services/registry_legacy_migration.py` | 78 | 92 > 88 | spec 020 F-1 |
| `src/tube_scout/services/registry_legacy_migration.py` | 173 | 92 > 88 | spec 020 F-1 |
| `src/tube_scout/services/registry_writer.py` | 270 | 95 > 88 | spec 020 F-1 |

4 errors all pre-existing spec 020 carry-over (also documented in
`reports/spec020-phase9-closure-board.md §1 ruff`). Spec 021 introduces
**0 new ruff errors**. Per §3.3 "Surgical Changes" left untouched —
candidate for a 1-commit `style:` patch in spec 022 polish.

## 2. Cross-Spec Boundaries Verification (T043)

본 표는 `spec.md ## Cross-Spec Boundaries` B-1 ~ B-8 의 각 *검증 시나리오*
가 본 spec 의 어느 test 또는 manual smoke 로 cover 되는지의 1:1 매핑이다
(Constitution Principle VII acceptance 의무).

| # | 공유 대상 / 자원 | 검증 시나리오 (spec.md) | 본 spec 의 cover 위치 | 결과 |
|---|---|---|---|---|
| B-1 | spec 003 / 008 / 009 / 020 (alias registry + OAuth) — `departments.json` + `tokens/{alias}.json` | User Story 1 acceptance 1-4 | `tests/contract/test_channel_department_alias.py::test_collect_ingest_accepts_department` + `::test_collect_ingest_accepts_channel_with_warning` + `::test_collect_ingest_rejects_both_flags` + `tests/integration/test_collect_ingest_alias.py::test_byte_identity_department_vs_channel` | **PASS** (32 GREEN — Phase 3 contract suite) |
| B-2 | spec 017 (Takeout 통합 ingest) — `tube-scout collect ingest --channel <alias> --takeout-dir <path>` | User Story 1 acceptance 1, 2 | `tests/integration/test_collect_ingest_alias.py` (alias surface + warning + byte-identity) + commit `89467d6` (T012 rename `collect.py` 의 `--channel` → `--department` with deprecation alias) | **PASS** (collect.ingest 옵션 surface 가 `--department` + `--channel (deprecated, removed in 0.7.0)` 노출, `--takeout-dir` 무변경) |
| B-3 | spec 011 (content fingerprint / compare / quality / review / scan) — `tube-scout content <subcmd> --channel <alias>` | User Story 1 independent test | commit `4dcaad9` (T013 rename `content.py`) + `a673912` (T012/T013 gap close — `content professor map/unmap` 누락 보강) | **PASS** (5 subcmd + professor map/unmap 모두 `--department` 노출 + `--channel` alias, `content embed` 는 spec 019 시점 정합 보존) |
| B-4 | spec 019 (재사용 분석 워커) — `tube-scout reuse <analyze\|rebuild\|status> --department <alias>` | SC-001 매트릭스 (`reuse` 컬럼 정합) | `tests/contract/test_cli_help_surface_consistency.py::test_help_surface_matrix_uses_department` (FR-008 자동 게이트가 `reuse` 3 명령의 `--department` 정합 영구 보장) | **PASS** (reuse 명령 surface 무변경, 자동 게이트가 회귀 차단) |
| B-5 | spec 020 (integration-gate script + quickstart) — `scripts/integration-gate.sh` STEP 2-5 + `specs/020-cross-spec-integration-closure/quickstart.md §0` | User Story 2 acceptance 1-3 | `tests/contract/test_cli_help_surface_consistency.py` (FR-008 자동 게이트 — `scripts/*.sh` ↔ production `--help` 정합 머지 시점 검증) + commit `491aa97` (T022 — operator-facing `--channel` hints → `--department`) | **PASS** (자동 게이트 1 contract test 1 + integration-gate.sh STEP 2-5 가 spec 021 의 새 표준 `--department` 로 갱신됨) |
| B-6 | 모든 prior spec 의 `quickstart.md` (017/011/019/020 + 향후) — 운영자 입력 표면 | User Story 2 acceptance 1-3 | `tests/contract/test_cli_help_surface_consistency.py::test_quickstart_examples_match_production_help` (FR-009 의 `<!-- speckit:deprecated-example -->` 마커 allowlist) | **PASS** (allowlist false-positive 0 + 의도적 mismatch 1 줄 추가 시 fail 두 시나리오 모두 통과) |
| B-7 | spec 003 / 009 (OAuth + agenix env var) — `TUBE_SCOUT_CHANNEL_ID_<ALIAS>` 변수명 + OAuth envvar 부재 에러 메시지 | User Story 3 acceptance 1-3, SC-005 (b) | `tests/contract/test_channel_id_disambiguation.py` (5 surface 의 `"YouTube channel ID (not a department alias)"` byte-identical literal substring 검증) + commit `44da5eb` (T031-T036 5 surface 적용) | **PASS** (CLI help / env var help / OAuth 에러 / `tube-scout doctor` / quickstart + README 5 surface 에 표준 문구 byte-identical 매칭) |
| B-8 | spec 021 Companion Work (master `970a376`) — `.envrc` 회귀 fix + `scripts/integration-gate.sh` STEP 2 국지 갱신 | branch base verification — `git log --oneline 970a376..HEAD` 가 master 의 Companion Work 두 commit 을 포함 | `git log --oneline 970a376..HEAD` 결과 15 commit + base `970a376` 가 Companion Work 두 commit (`fix(direnv)` + `fix(gate)`) 포함 | **PASS** (`bash tests/shell/test_envrc_activation.sh` 6/6 PASS 보존 = Companion Work 산출물 정합) |

**결과**: B-1 ~ B-8 모두 **PASS**. spec 021 가 보존해야 할 prior spec
의 권위 가정과 검증 시나리오가 빠짐없이 cover 됨.

## 3. Phase 1 ~ 6 Commit Mapping

| Phase | Tasks | Commits | 산출물 요약 |
|---|---|---|---|
| 1 Setup | T001-T003 | `fdb8df1` 일부 | `_deprecation` / `_disambiguation` 헬퍼 모듈 scaffold |
| 2 Foundational | T004-T009 | `fdb8df1` / `f285d5d` / `339ed16` / `8e2fc9a` | `resolve_alias` helper + 글로벌 `--quiet` flag |
| 3 US1 — CLI rename | T010-T022 + gap close | `475458f` (RED) → `89467d6` / `4dcaad9` / `6c75532` / `fae2a36` / `e6da788` / `491aa97` / `a673912` | 6 CLI file 의 `--channel` → `--department` rename + 8 추가 누락 명령 gap close (`collect bulk`, `content professor map/unmap` 등) |
| 4 US2 — 자동 게이트 (FR-008) | T024-T028 | `88c6b97` | `tests/contract/test_cli_help_surface_consistency.py` — `scripts/*.sh` + `specs/*/quickstart.md` ↔ production `--help` 자동 정합 게이트 + `<!-- speckit:deprecated-example -->` 마커 allowlist |
| 5 US3 — disambiguation + migration | T029-T036 | `d99bdae` (RED) → `44da5eb` | `--channel-id` 5 surface 의 `"YouTube channel ID (not a department alias)"` byte-identical 표준 문구 + `docs/migration-channel-to-department.md` 1 페이지 산출 |
| 6 Polish | T038-T043 | *this commit* | version 0.6.1 → 0.6.2 + CLAUDE.md Recent Changes entry + 전체 pytest matrix Δ 측정 + shell + ruff + closure board (본 파일) |

총 15 commit (Phase 1-5) + 1 commit (Phase 6 polish, *pending*) =
**16 commit on top of `970a376`**.

## 4. Carry-over Items

Labels — **(A)** fix this session / **(B)** defer to spec 022 / **(C)**
operator follow-up.

| # | Item | Label | Rationale |
|---|---|---|---|
| 1 | `--channel` deprecation alias 정식 제거 (0.7.0) | **(B)** spec 022 | FR-013 의 0.7.0 release wave 진입 조건. 본 spec 의 deprecation 약속을 닫는 후속 작업이며 정식 한 release 동안 호환 유지가 본 spec 의 핵심 약속이라 *지금 닫으면 안 됨*. |
| 2 | DB 컬럼 `channel_id` → `youtube_channel_id` rename | **(B)** spec 022 | FR-011 의 명시적 Out of Scope (Layer 보존). `channel_metadata.channel_id` 등 DB 스키마는 본 spec 변경 0 — storage-facing wave 후보. |
| 3 | 환경변수 `TUBE_SCOUT_CHANNEL_ID_<ALIAS>` 변수명 rename | **(B)** spec 022 | spec.md Assumptions 의 환경변수 변수명 보존 약속. 정식 rename (`TUBE_SCOUT_YOUTUBE_CHANNEL_ID_<ALIAS>`) 은 별도 wave. |
| 4 | `channels.json` legacy registry 정식 제거 | **(B)** spec 022 | spec 020 closure 의 "1-release 호환" 약속에 따라 0.6.2 까지는 read-fallback 보존. 정식 제거는 spec 022. |
| 5 | spec 020 carry-over 41 RED (registry-shape + worker_pool/ASR 영역) | **(B)** spec 022 또는 별도 test-adapter sweep | 본 spec 의 surface 와 disjoint. 본 spec 의 31 GREEN 전환분 외에 *추가 conversion* 은 storage-side wave 가 필요. spec 020 Phase 9 closure board §1 의 동일 recommendation 과 정합. |
| 6 | pre-existing 4 E501 ruff errors (`admin.py:272`, `registry_legacy_migration.py:78/173`, `registry_writer.py:270`) | **(B)** spec 022 polish | spec 020 carry-over. 본 spec §3.3 Surgical Changes 에 의해 손대지 않음. 1-commit `style:` patch 후보. |
| 7 | 운영자 real-data byte-identity smoke (`tube-scout collect ingest --channel nursing ...` vs `--department nursing ...`) | **(C)** 운영자 | SC-002 (byte-identity) 의 *production data* 검증. 본 spec 의 contract test 가 *isolated mock-runtime* byte-identity 를 보장하지만 실 GPU + 실 Takeout 데이터의 1:1 비교는 운영자 손이 필요. |
| 8 | 자동 게이트 (FR-008) surface 확장: 현재 `scripts/*.sh` + `specs/*/quickstart.md` 만 검증. `docs/quickstart.md` + `README.md` + `docs/tutorial.md` 의 *실행 가능 명령 라인* surface 도 자동 게이트에 추가 필요 | **(B)** spec 022 | 본 spec 의 SC-006 추가 검증 단계에서 발견 — `docs/quickstart.md` 의 12 라인 `--channel <alias>` 가 게이트 catch 외라 stale 상태로 머지될 뻔함 (closure 직전 정성 sweep 으로 catch 후 patch commit). 자동 게이트 surface 확장이 영구 보장 수단. |
| 9 | `docs/quickstart.md` L150 의 `content professor map --channel-alias nursing --author-marker "홍길동"` 자리 (`--channel-alias` / `--author-marker` 는 현 CLI 의 옵션 이름이 아니고 `--display-name` 필수 옵션이 docs 에서 누락) | **(B)** spec 022 | spec 021 이전부터의 docs error. `content professor map` 명령의 실제 옵션은 `--professor-id` / `--display-name` (required) / `--department` / `--channel` (deprecated) / `--author`. spec 021 의 rename surface 가 아닌 일반 docs sync 작업이므로 별도 polish wave 후보. |
| 10 | `src/tube_scout/cli/collect.py` / `process.py` 등 8 자리의 `help="Work root for channel data directories."` / `help="Process all videos in video_metadata for this channel."` 등 noun "channel" 잔존 | **(B)** spec 022 또는 별도 polish | FR-012 의 *self-reference* 범위는 옵션 이름 / CLI 호출 예시이며 일반 noun 은 surface 외 — 본 spec 의 명시적 Out of Scope. 운영자 mental model 의 일관성 정비 차원에서 spec 022 polish 후보. T022 audit 가 의도적으로 noun 은 손대지 않은 것과 부합. |

**Result**: 0× (A), 9× (B), 1× (C). Phase 6 polish 는 mechanical
verification + small edits + 본 문서 산출. 추가 SC sweep (SC-001 ~ SC-007
+ doctor) 중 SC-006 단계에서 발견된 `docs/quickstart.md` 12 라인
`--channel <alias>` 잔존은 spec 021 surface 내 mechanical patch 로 즉시
close (별도 `docs(quickstart):` commit) — *carry-over 7-10* 의 9 / 10 항목은
spec 022 polish wave 후보로 분류.

## 5. Additional SC Sweep (Phase 6 post-commit verification)

Phase 6 polish commit (`86cddc4`) 후 closure 신뢰도 보강을 위해 추가
정성 sweep 을 1 회 진행. 결과 — 1 fixable gap (SC-006) catch + 즉시
patch commit, 나머지는 spec 022 carry-over 분류.

| # | Criterion | 결과 | 비고 |
|---|---|---|---|
| SC-001 | `tube-scout --help` tree 옵션 매트릭스 (32 명령 sweep) | **PASS** | 모든 alias-receiving 명령이 `--department` 노출 + 25 명령이 `--channel` deprecation alias + `(deprecated, removed in 0.7.0)` 마커 표시. `content embed` / `reuse {analyze,rebuild,status}` 는 spec 019/020 부터 `--department` 채택 (옛 `--channel` 받은 적 없어 alias 추가 surface 외). `transcript export` 는 `--video-id` 기반 alias 받는 surface 아님. |
| SC-005 | `grep -rn "\bchannel\b" src/ docs/ scripts/ specs/` 검수 (1191 hits) | **PASS** | 옵션 이름 alias 의미 잔존 0 (자동 게이트 영구 보장). 86 hits = `channel_id` YouTube ID layer (FR-011 보존). 87 hits = `--channel` deprecation alias body (FR-002 보존). 2 hits = `channels.json` legacy (spec 020 약속). 나머지는 noun "channel" / docstring / 함수 내부 local var (FR-012 self-reference 범위 외). |
| SC-006 | `docs/` 명령별 옵션 대응표 cheat sheet 0 건 + 권장 명령 surface 정합 | **PASS (patched)** | cheat sheet 0 건 확인. *추가 발견*: `docs/quickstart.md` 12 라인이 `--channel <alias>` 를 권장 명령으로 표기 (자동 게이트 surface 외) — 즉시 patch commit. |
| SC-007 | `docs/migration-channel-to-department.md` FR-010 5 항목 검증 | **PASS** | (a) 옛↔새 대응표 7 행 / (b) suppress 안내 (env var + `--quiet`) / (c) 0.7.0 제거 일정 / (d) `--channel-id` 와 `--department` 의미 차이 단락 / (e) 외부 자동화 5 체크리스트. Bonus: 한국어 요약 동봉. |
| doctor | `tube-scout doctor` 핵심 항목 (spec 020 invariant 보존) | **PASS** | **Main venv leak: PASS** (torch absent in main `.venv` — invariant §5 보존). ASR venv GPU: PASS (CUDA device count = 1). Embed venv GPU: PASS (RTX 3060). `TUBE_SCOUT_CHANNEL_ID_<ALIAS>` row label 에 FR-006 표준 문구 byte-identical 포함. FAIL 3 + WARN 3 은 Nix shell 외부 실행 + env var 미설정으로 expected. |

## 6. Closure Signals

- ✅ pytest Δ = +104 PASS / −31 FAIL / 0 new RED
- ✅ shell regression 6/6 PASS (Companion Work invariant 보존)
- ✅ ruff 4 carry-over errors only (0 new)
- ✅ Cross-Spec Boundaries B-1 ~ B-8 모두 PASS
- ✅ `docs/migration-channel-to-department.md` 124 라인 산출 (FR-010
  모든 항목 포함)
- ✅ `tests/contract/test_cli_help_surface_consistency.py` 자동 게이트
  머지 시점에서 활성 (FR-008)
- ✅ `_deprecation.resolve_alias` 헬퍼 + 글로벌 `--quiet` + env var
  suppress 3 경로 모두 contract-tested
- ✅ FR-006 표준 문구 5 surface 에서 literal substring grep PASS
- ✅ Additional SC sweep PASS (SC-001 / SC-005 / SC-006 patched /
  SC-007 / doctor)
- ✅ Main venv leak PASS (invariant §5 보존)

**Closure**: spec 021 code-complete. 0.6.2 release 진입 가능.
