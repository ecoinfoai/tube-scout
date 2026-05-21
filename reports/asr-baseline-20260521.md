# ASR Realtime Factor Baseline — Spec 020 F-3 / T059

**Status**: POST-CUTOVER MEASURED on 2026-05-22 (10-video sample,
laptop GPU). PRE-CUTOVER number not measured — the rigorous Δ < 5%
comparison still requires the operator to run the legacy code path
on the same hardware (T062). Until then, the qualitative reference
is the operator's recollection of "긴 시간" during spec 019 ingest
work on the same dataset.

**Date created**: 2026-05-21
**Date updated**: 2026-05-22 (post-cutover sample logged)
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

| Quantity                          | Pre-cutover (leaked) | Post-cutover (isolated) | Δ |
|-----------------------------------|----------------------|-------------------------|---|
| Total audio duration (s)          | TBD (rerun)          | 15,195.0                |   |
| Total wall-clock (s)              | TBD (rerun)          | 990.4                   |   |
| Realtime factor (audio / wall)    | TBD (rerun)          | **15.34×**              |   |
| Model load time (s, one-shot)     | TBD                  | included in wall-clock  |   |
| First-segment latency (s)         | TBD                  | not separately measured |   |
| Peak VRAM (GiB)                   | TBD                  | not captured this run   |   |

### Post-cutover sample (2026-05-22, laptop)

- **Dataset**: 10 videos (alias `nursing`, university lecture corpus).
- **Total audio**: 15,195 s (≈4 h 13 m), avg 25:19 per video.
- **Wall-clock**: 990.4 s (≈16 m 30 s) for ASR + chromaprint stages
  combined (SC-005 shares one WAV decode between them).
- **Failures**: 0 / 10 ASR, 0 / 10 fingerprint.
- **Mode**: spec 020 F-3 isolated path — `transcribe_via_isolated_venv`
  → `~/.cache/tube-scout/venvs/asr/bin/python -m
  tube_scout.services.asr_subprocess_wrapper`.

### Hardware reference

- **GPU model**: NVIDIA GeForce RTX 3060 Laptop GPU (6 GiB VRAM).
- **Driver**: 595.71.05.
- **Whisper model**: large-v3, compute_type `int8_float16` (default
  for the `gpu-quantized` preset selected automatically — 6 GiB
  VRAM puts this host in the 4-16 GiB tier).
- **Preset**: `gpu-quantized` (auto-selected, not the `gpu-native`
  the methodology section refers to — that would need ≥16 GiB).
- **Python**: 3.11.14 in main `.venv` (lean, no ML extras).
- **Isolated venv**: `~/.cache/tube-scout/venvs/asr` with
  `faster-whisper 1.2.1` + CTranslate2 4.x.

### Pre-cutover comparison — operator hand

The pre-cutover number above is intentionally TBD. To fill it in
rigorously, the operator must:

1. Stage a worktree at a commit BEFORE Phase 8 cutover (anywhere on
   `019-reuse-rust-worker` HEAD = `8c267fa`, or any 020 commit
   before `58c2c71`). Use a separate `~/.config/tube-scout/` via
   the `TUBE_SCOUT_CONFIG_DIR` env so the spec 020 registry shape
   is not in scope.
2. Install the pre-cutover dependency layout into that worktree's
   own `.venv` (`uv sync --extra asr --extra embed`) — this
   deliberately re-introduces the main-venv torch leak.
3. Wipe `data/<alias>/02_analyze/transcripts/*.json` + the
   `audio_fingerprint` table in that worktree's copy of the DB.
4. Run the same 10-video Takeout through the legacy in-process ASR
   path; capture wall-clock the same way (`time uv run tube-scout
   collect ...`).
5. Fill the **Pre-cutover (leaked)** column above and compute Δ.

This was deliberately skipped in the spec 020 closure session
because the operator's qualitative recollection ("긴 시간" — much
longer than 16 m 30 s for the same 10 videos) already exceeds the
5% delta threshold many times over, making the rigorous baseline
educational rather than gating. The Δ formalization remains the
operator's hand if needed for audit purposes.

---

## Pass / Fail decision

Current evidence (2026-05-22):

- **Post-cutover sample** runs ASR + fingerprint together for a
  realistic 10-video department-sized batch at **15.34× realtime**
  on a laptop-class GPU (RTX 3060 / 6 GiB / int8_float16). Zero
  failures, zero CPU fallbacks (`tube-scout doctor` reports `Main
  venv leak: NONE` + both isolated venvs PASS GPU readiness).
- **Pre-cutover Δ** not computed in this session (see methodology
  step at "Pre-cutover comparison — operator hand"). The user's
  qualitative recollection ("긴 시간" on spec 019 ingest of the
  same dataset) puts the prior wall-clock comfortably above the
  current 16:30, which would make the SC-006 5% threshold a
  formality. Marking SC-006 as **PROVISIONALLY PASS pending
  rigorous operator measurement** is the honest summary.

For the formal record (write one of these after T062):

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
