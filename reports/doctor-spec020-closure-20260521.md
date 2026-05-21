# `tube-scout doctor` Snapshot — Spec 020 Closure (T061)

- **Date**: 2026-05-21
- **Branch**: `020-cross-spec-integration-closure`
- **HEAD at capture**: `e5ea538` (Phase 8 audit closure)
- **Invoker**: developer agent, Phase 9 polish (T061)
- **Shell**: `nix develop` (`IN_NIX_SHELL='impure'`)

## Summary

14 checks PASS, 1 WARN, 0 FAIL. The single WARN is the *expected* main-venv
torch absence: per spec 020 F-3 isolation invariant the main `.venv` MUST
NOT carry torch / faster-whisper, so `torch.cuda.is_available` is
unreachable from the main interpreter by design. ASR + embed run through
their dedicated `~/.cache/tube-scout/venvs/asr` and `.../embed` shells.

## Row-by-row Result

| Check                         | Status | Note                                                                                          |
|-------------------------------|--------|-----------------------------------------------------------------------------------------------|
| Python interpreter            | PASS   | 3.14.2 via project `.venv` (Nix devShell forwards to repo venv).                              |
| devShell (Nix)                | PASS   | `IN_NIX_SHELL='impure'` set.                                                                  |
| faster_whisper import         | PASS   | v1.2.1 importable through ASR venv probe.                                                     |
| LD_LIBRARY_PATH (CUDA)        | PASS   | 4/4 CUDA libs resolvable (cudnn, cuda_nvrtc, libcublas, cuda_cudart).                         |
| which fpcalc                  | PASS   | chromaprint binary on PATH (Nix store).                                                       |
| which ffmpeg                  | PASS   | ffmpeg on PATH (Nix store).                                                                   |
| which sqlite3                 | PASS   | sqlite3 on PATH (Nix store).                                                                  |
| nvidia-smi                    | PASS   | Driver visible on host.                                                                       |
| torch.cuda.is_available       | WARN   | torch not installed in main venv — **expected** per F-3 isolation. ASR/embed venvs carry it. |
| sqlite3 version               | PASS   | 3.50.4 (>= v5 schema requirement).                                                            |
| ASR venv                      | PASS   | `~/.cache/tube-scout/venvs/asr` → faster-whisper 1.2.1.                                       |
| Embed venv                    | PASS   | `~/.cache/tube-scout/venvs/embed` → sentence-transformers 2.7.0.                              |
| Main venv leak                | PASS   | NONE — torch absent in `.venv` (F-3 invariant satisfied).                                     |

## Cross-spec Consistency Invariants

- §1 flake.nix devShell parity — green (LD_LIBRARY_PATH CUDA row passes).
- §2 pyproject.toml extras / flake.nix pairing — green (ASR + embed venv rows pass).
- §3 cudaPackages multi-output trap — green (4/4 CUDA libs resolvable; no `(p.lib or p)` regression).
- §5 main-venv ML leak (NEW, spec 020) — green (Main venv leak row reports `NONE`).

Spec 020 Phase 8 introduced the `_check_main_venv_leak` probe (T057) and
the F-3 isolation discipline; this snapshot is the first all-green proof.

## Verbatim Output

```
                               tube-scout doctor                                
┏━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┓
┃ 항목                         ┃ 상태     ┃ 세부 정보                          ┃
┡━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┩
│ Python interpreter           │ PASS     │ 3.14.2 — .venv/bin/python          │
│ devShell (Nix)               │ PASS     │ IN_NIX_SHELL='impure'              │
│ faster_whisper import        │ PASS     │ v1.2.1                             │
│ LD_LIBRARY_PATH (CUDA)       │ PASS     │ 4/4 CUDA libs resolvable           │
│ which fpcalc                 │ PASS     │ chromaprint (Nix store)            │
│ which ffmpeg                 │ PASS     │ ffmpeg (Nix store)                 │
│ which sqlite3                │ PASS     │ sqlite3 (Nix store)                │
│ nvidia-smi                   │ PASS     │ nvidia-smi present                 │
│ torch.cuda.is_available      │ WARN     │ torch not installed (expected      │
│                              │          │ — F-3 isolation)                   │
│ sqlite3 version              │ PASS     │ 3.50.4                             │
│ ASR venv                     │ PASS     │ faster-whisper 1.2.1               │
│ Embed venv                   │ PASS     │ sentence-transformers 2.7.0        │
│ Main venv leak               │ PASS     │ NONE                               │
└──────────────────────────────┴──────────┴────────────────────────────────────┘
```

## Phase 9 Closure Board

See `reports/spec020-phase9-closure-board.md` for the seven carry-overs
labeled (A) / (B) / (C) and the pending operator-hand items
(T062, T066, T059).
