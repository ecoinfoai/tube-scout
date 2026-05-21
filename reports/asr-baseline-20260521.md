# ASR Realtime Factor Baseline — Spec 020 F-3 / T059

**Status**: PLACEHOLDER — operator to fill in Phase 9 T062 after
running on the production GPU machine.

**Date created**: 2026-05-21
**Branch**: 020-cross-spec-integration-closure
**Spec section**: SC-006 (FR-010) — GPU realtime factor must not
regress more than 5% between the pre-cutover (main-venv-leaked)
state and the post-cutover (isolated `[asr]` venv) state.

---

## Why this file is a placeholder

The Phase 8 / Story 5 implementation (T053-T057) cuts over the
canonical ASR ingest path to invoke
`tube_scout.services.asr_subprocess_wrapper` inside the isolated
`~/.cache/tube-scout/venvs/asr/` venv. The benchmark required to
confirm SC-006 needs:

1. A real CUDA GPU (the developer container does not have one — see
   `tube-scout doctor` LD_LIBRARY_PATH CUDA row WARN status on this
   host).
2. Real Takeout-decoded audio (one full department of mp4 files) so
   the elapsed-time signal is not dominated by model load overhead.
3. The same physical machine for both measurements so the comparison
   is apples-to-apples.

Those three preconditions are operator-side (T062 / Phase 9). This
file captures the methodology so the numbers can be dropped in
without re-deriving the protocol.

---

## Methodology

### Step 1 — Pre-cutover baseline (leaked main venv)

Before the spec 020 closure is merged to master, the developer can
still simulate the pre-fix state by running the legacy in-process
path. The `--preset gpu-pool` and pre-spec-017 commands still hold
the historical behavior:

```bash
nix develop .#gpu
uv sync --extra asr      # installs torch + faster-whisper into main .venv (leak)
TUBE_SCOUT_ASR_PRESET=gpu-native \
  uv run tube-scout collect process-audio \
    --channel <dept-alias> \
    --all-takeout \
    --preset gpu-native \
    --skip-fingerprint \
    --keep-audio  # so the next run reuses the same WAVs
```

Capture:

- Total elapsed wall-clock time.
- Total audio duration (sum of `duration` from each transcript JSON).
- Compute `realtime_factor = audio_duration / wall_clock`.

Record: `realtime_factor_leaked = <X>x` (expected reference ~17x on
A6000 + large-v3 + float16 per audit v3 baseline).

### Step 2 — Post-cutover isolation (clean main venv)

```bash
uv sync                                # rebuild lean main .venv (no [asr] extra)
tube-scout doctor --sync-isolated-venvs # creates ~/.cache/tube-scout/venvs/asr
tube-scout doctor                       # confirm `Main venv leak: NONE`
TUBE_SCOUT_ASR_PRESET=gpu-native \
  uv run tube-scout collect ingest \
    --channel <dept-alias> \
    --takeout-dir <takeout-root> \
    --force
```

`collect ingest` is the canonical spec 017/020 path that routes
through `unified_ingest.transcribe_via_isolated_venv` → the
subprocess wrapper. Capture the same three numbers as Step 1 and
compute `realtime_factor_isolated`.

### Step 3 — Acceptance

SC-006 / FR-010 pass condition:

```
(realtime_factor_leaked - realtime_factor_isolated) / realtime_factor_leaked < 0.05
```

i.e. the isolated path may slow down by at most 5%.

---

## Data point template

Fill in when the operator runs the benchmark on real hardware:

| Quantity                          | Pre-cutover (leaked) | Post-cutover (isolated) | Δ |
|-----------------------------------|----------------------|-------------------------|---|
| Total audio duration (s)          | TBD                  | TBD                     |   |
| Total wall-clock (s)              | TBD                  | TBD                     |   |
| Realtime factor (audio / wall)    | TBD                  | TBD                     |   |
| Model load time (s, one-shot)     | TBD                  | TBD                     |   |
| First-segment latency (s)         | TBD                  | TBD                     |   |
| Peak VRAM (GiB)                   | TBD                  | TBD                     |   |

Hardware reference:

- GPU model: TBD
- Driver / CUDA / cuDNN versions: TBD (`nvidia-smi`, `tube-scout doctor`)
- Whisper model: large-v3 (float16 unless explicitly downgraded)
- Preset: `gpu-native`

---

## Pass / Fail decision

Write one of:

- **PASS** — `Δ < 5%`. Spec 020 SC-006 satisfied. Add the report file
  path to `reports/integration-gate-spec020-closure.md` (T062).
- **FAIL** — `Δ ≥ 5%`. Document the suspected root cause (subprocess
  fork overhead, separate VRAM allocator state, etc.) and open a
  follow-up issue. Closure of spec 020 is blocked until either the
  regression is closed or the SC-006 threshold is renegotiated with
  the operator.

---

## Cross-references

- `specs/020-cross-spec-integration-closure/contracts/asr_embed_isolation.contract.md`
  — lines 60-68 pin the acceptance scenarios.
- `specs/020-cross-spec-integration-closure/research.md` R-1, R-2 —
  decisions behind the two-venv pattern.
- `src/tube_scout/services/isolated_venv.py` — helper module
  implementing R-1 + R-2.
- `src/tube_scout/services/asr_subprocess_wrapper.py` — wrapper
  module exercised by the benchmark.
- `tube-scout doctor` Main venv leak row — confirms the pre-condition
  before Step 2.
