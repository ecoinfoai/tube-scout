<!--
  Closure board template — used by all spec waves from spec 023 onwards.
  Origin: spec 023 FR-D-2 (closure protocol meta).
  Extended: spec 024 FR-022/FR-023 (Operator quickstart gate added).

  Four NON-NEGOTIABLE gate rows MUST be included in every wave's closure board:
    1. Algorithm trust gate                    (operator-facing analysis acceptance)
    2. Operator narrative-acceptance gate      (UI/report comprehension verification)
    3. Destructive re-run gate                 (idempotency + multi-run schema integrity)
    4. Operator quickstart gate                (★ added spec 024 — end-to-end shell automation
                                                on operator GPU machine + Takeout archive)

  Why 4 NON-NEGOTIABLE: spec 022 F12/F13 + spec 023 surfaced runtime
  defects (Rust worker INSERT column drift / table-UNIQUE collision on
  second `--force`) that no unit/integration test could reproduce —
  they required a fresh checkout + fresh `.venv` + real Takeout archive
  on operator hardware. The Operator quickstart gate is therefore
  NON-NEGOTIABLE for any schema-touching wave or review workflow change.

  Scale safety post-closure target row is OPTIONAL — include when the wave
  has a measurable scale ambition (e.g. 2000+ video dataset, multi-department
  bulk run). Mark `⬜ post-closure deferred` when applicable.

  How to use:
    1. Copy this file to `reports/spec<NNN>-closure-board.md`.
    2. Replace placeholders `<...>` with wave-specific evidence.
    3. Keep all four NON-NEGOTIABLE gate rows verbatim — Status starts as ⬜.
    4. Operator fills Sign-off cells with ✅ + 1-line rationale at acceptance time.
    5. Append wave-specific sections (Phase mapping, Carry-overs, Cross-spec
       invariants) following the spec 022 + spec 023 + spec 024 pattern.

  Reference patterns:
    - reports/spec022-closure-board.md  (production-runtime 안정화)
    - reports/spec023-closure-board.md  (analysis trust + operator narrative)
-->

# Spec `<NNN>` — `<wave title>` Closure Board

- **Date**: `<YYYY-MM-DD>`
- **Branch**: `<NNN>-<wave-slug>`
- **HEAD at capture**: `<short-sha>` (`<one-line phase status>`)
- **Base**: `<base-branch> <base-sha>` (`<previous wave closure>`)
- **Version**: `<prev>` → `<next>` (release type 결정)
- **Status**: `<code-complete / pending operator sign-off / etc.>`

`<1-2 sentence wave summary>`

---

## 1. Cross-Spec Boundaries 검증 매핑

`specs/<NNN>-.../spec.md` 의 Constitution VII Cross-Spec Boundaries 항목별
*권위 보존* 검증:

| Boundary | 권위 | 본 wave 의 처리 | 검증 |
|---|---|---|---|
| `<B-1>` `<spec name + 권위 surface>` | `<권위 정의 위치>` | `<본 wave 가 한 일 / 무변경 항목>` | `<test name + count>` |
| `<B-2>` ... | ... | ... | ... |

**`<N>/<N>` boundaries PASS** — `<권위 침범 범위 평가>`.

---

## 2. Phase Commit 매핑

base `<base-sha>` 위 **`<N>` commit** 으로 spec `<NNN>` 종결.

### Phase 1 — Setup

```
<short-sha>  <commit message>
```

### Phase 2 — Foundational

```
<short-sha>  <commit message>
```

`<Phase deliverable narrative — 무엇이 적재됐는지 / 어떤 GREEN 적재>`.

### Phase N — `<User Story / Polish>` (`<priority>`)

```
<short-sha>  <commit message>
```

### Phase 합계

| Phase | Commit 수 | 누적 |
|---|---|---|
| 1 Setup | `<n>` | `<n>` |
| ... | ... | ... |
| **Total** | **`<N>`** | — |

---

## 3. Final State Evidence

### 3.1 pytest matrix

```
uv run pytest tests/unit tests/integration tests/contract --no-cov -q
```

| Bucket | Base `<base-sha>` | HEAD `<head-sha>` | Δ |
|---|---|---|---|
| PASS  | `<n>` | `<n>` | `<+/-n>` |
| FAIL  | `<n>` | `<n>` | `<+/-n>` |
| SKIP  | `<n>` | `<n>` | `<+/-n>` |
| xfailed | `<n>` | `<n>` | `<+/-n>` |

`<신규 RED 0 / pre-existing failure 명시>`.

### 3.2 Ruff lint

```
uv run ruff check .
# All checks passed!
```

본 wave 신규 ruff error: **`<n>`**.

### 3.3 Cargo test (Rust, if applicable)

```
cd rust && cargo test -p <crate>
```

`<신규 test suite 명세 + GREEN 확인>`.

### 3.4 Shell regression

```
bash tests/shell/<runner>.sh
```

`<결과 / 보존 여부>`.

### 3.5 doctor

```
tube-scout doctor
```

- 모든 probe PASS — *특히 `Main venv leak: PASS`* (invariant §5).

### 3.6 Operator zero-base walkthrough (post-closure)

`<quickstart.md or ops walkthrough 보고서 link>` 의 phase 별 결과 적재.

---

## 4. Final 판정 Table

**중요**: Sign-off cell 은 *operator acceptance 시점* 에 ✅ + 1-line rationale
직접 적재. 본 closure board 적재 시점에는 ⬜ 보존.

| Gate | Status | Evidence | Sign-off |
|---|---|---|---|
| TDD discipline | ⬜ | `<RED-before-GREEN evidence>` | _운영자 ✅ + 1-line_ |
| Lint (ruff) | ⬜ | `uv run ruff check .` 0 violations | _운영자 ✅ + 1-line_ |
| Security review | ⬜ | No hardcoded secrets, no shell injection, agenix-managed | _운영자 ✅ + 1-line_ |
| Pytest unit | ⬜ | `uv run pytest tests/unit --no-cov` all green | _운영자 ✅ + 1-line_ |
| Pytest integration | ⬜ | `uv run pytest tests/integration` green | _운영자 ✅ + 1-line_ |
| Pytest contract | ⬜ | `uv run pytest tests/contract` green | _운영자 ✅ + 1-line_ |
| Cargo test (Rust, if applicable) | ⬜ | `cargo test -p <crate>` green | _운영자 ✅ + 1-line_ |
| `tube-scout doctor` | ⬜ | All probes PASS — `Main venv leak: PASS` 보존 (invariant §5) | _운영자 ✅ + 1-line_ |
| **Algorithm trust gate (★ NON-NEGOTIABLE — spec 023 FR-D-1)** | ⬜ | `<10-video or wave-specific acceptance dataset 결과>` | _운영자 ✅ + 1-line_ |
| **Operator narrative-acceptance gate (★ NON-NEGOTIABLE — spec 023 FR-D-1)** | ⬜ | `<운영자가 wave 산출물의 "왜 / 어떻게" 답을 N분 안에 도출 evidence link>` | _운영자 ✅ + 1-line_ |
| **Destructive re-run gate (★ NON-NEGOTIABLE — spec 023 FR-D-1)** | ⬜ | `<--force 재실행 PASS evidence + multi-run row 정합>` | _운영자 ✅ + 1-line_ |
| **Operator quickstart gate (★ NON-NEGOTIABLE — spec 024 FR-022/FR-023)** | ⬜ | `<tests/shell/operator-zero-base-spec<NNN>.sh 실행 결과 — 6 Phase + 4 SQLite invariant 모두 PASS, fresh checkout + fresh .venv + 실 Takeout archive 기반>` | _운영자 ✅ + 1-line_ |
| **Scale safety post-closure target (★ OPTIONAL — include when wave has scale ambition)** | ⬜ | `<큰 dataset 검증 결과 — 첫 production wave 의 deferred 적재>` | _post-closure_ |

---

## 5. Carry-overs (Out of Scope, deferred)

본 wave 가 *발견했지만 처리 안 한* 결함 / refactor 후보:

| # | 항목 | 출처 | 권고 처리 |
|---|---|---|---|
| 1 | `<항목>` | `<출처 phase + concern>` | `<spec NNN 또는 follow-up wave>` |

---

## 6. Cross-spec invariants check

CLAUDE.md `Consistency Invariants` §1-§5 의 본 wave 영향:

| Invariant | 본 wave 영향 | 검증 |
|---|---|---|
| §1 flake.nix devShell variants 동기화 | `<영향 / 무변경>` | `<evidence>` |
| §2 pyproject.toml extras 와 flake.nix pair | `<영향 / 무변경>` | `<evidence>` |
| §3 cudaPackages multi-output trap | `<영향 / N/A>` | `<evidence>` |
| §4 §11 self-check additions | `<영향 / 검증>` | `<evidence>` |
| §5 Main `.venv` lean | `<영향 / 검증>` | `tube-scout doctor` `Main venv leak: PASS` |

---

## 7. Closure 판정

| 게이트 | 결과 |
|---|---|
| FR 추적률 (FR-... + SC-...) | `<PASS / 운영자 sign-off 후>` |
| Phase code-complete | `<PASS + commit count>` |
| Cross-Spec Boundaries 보존 | `<N/N PASS>` |
| pytest matrix Δ (신규 RED 0) | `<PASS / sweep evidence>` |
| Ruff (신규 0) | `<PASS>` |
| Cargo test (if applicable) | `<PASS / N/A>` |
| Shell regression | `<PASS>` |
| doctor (`Main venv leak: PASS` 포함) | `<PASS / 운영자 검증>` |
| **Algorithm trust gate** | ⬜ |
| **Operator narrative-acceptance gate** | ⬜ |
| **Destructive re-run gate** | ⬜ |
| **Operator quickstart gate** | ⬜ |
| **Scale safety post-closure target (if applicable)** | ⬜ |

**Final**: `<CLOSURE BOARD 판정 결과>`.

---

## 8. 참조

- spec: `specs/<NNN>-.../spec.md`
- tasks: `specs/<NNN>-.../tasks.md`
- plan: `specs/<NNN>-.../plan.md`
- research: `specs/<NNN>-.../research.md`
- contracts: `specs/<NNN>-.../contracts/*.md`
- 본 closure board: `reports/spec<NNN>-closure-board.md`
- closure board 영구 template: `reports/templates/closure-board-template.md`
- 이전 wave closure board: `reports/spec<NNN-1>-closure-board.md`
- Commits: `<base-sha>..<head-sha>` (`<N>` commit)
