//! JSON-line progress emitter for the orchestrator IPC stream.
//!
//! Contract reference:
//! `specs/019-reuse-rust-worker/contracts/worker-protocol.md §3` — every
//! emitted record is *exactly one* JSON object terminated by `\n` on
//! stdout. The Python orchestrator reads line-by-line via `Popen.stdout`
//! and updates a Rich progress bar from each record.
//!
//! Three record flavors share the same writer:
//!
//! * §3.1 progress record (`emit`) — phase + done/total + ETA.
//! * §3.2 warning record (`emit_warning`) — recoverable per-video skip;
//!   intentionally omits `done` / `total` / `eta_sec` so the orchestrator
//!   can distinguish status updates from progress updates without
//!   sniffing a sentinel field.
//! * §3.3 done summary (`emit_done`) — final progress record with an
//!   inlined [`WorkerSummary`] object.
//!
//! ETA model (per the task spec): the emitter tracks the wall-clock
//! `start_ts` and `done_at_phase_start` of the *current* phase. On a
//! phase change those two anchors reset, so ETA is always computed
//! against in-phase throughput rather than a global average that would
//! be skewed by tier-1's much higher pair rate vs tier-2's deep audit.
//! When fewer than one pair has completed in the current phase the
//! divisor is zero and ETA falls back to `0.0` — this matches the
//! contract's "0 when avg pair time not yet measurable" clause and is
//! also what the `init` / `done` phases emit by definition.
//!
//! Writer injection: the public type is generic over `W: Write + Send`
//! so that unit tests can wire in a `Vec<u8>` buffer and inspect the
//! exact bytes that would have hit stdout. The convenience constructor
//! [`ProgressEmitter::new`] erases the writer behind
//! `Box<dyn Write + Send>` and locks `std::io::stdout()` once at
//! construction time, avoiding the per-call re-lock that
//! `std::io::stdout().lock()` would impose.
//!
//! T039 introduces the emitter API only; `main.rs` wiring lands in T042
//! once the orchestration loop knows when to call which phase.

use std::io::{self, Write};

use chrono::{SecondsFormat, Utc};
use serde::Serialize;

/// Worker-protocol §3.1 phase enum. The wire format is the lowercase
/// kebabless name (`"init"`, `"tier1"`, ...), which is enforced by the
/// `From<Phase> for &'static str` impl rather than `serde::Serialize` —
/// emitting via a string constant keeps the JSON output identical
/// whether the caller is in the binary path or a unit test, without
/// depending on an external rename-all attribute.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Phase {
    Init,
    Tier1,
    Tier2,
    Writing,
    Done,
}

impl Phase {
    /// Wire-format string for the `"phase"` JSON field.
    fn as_str(self) -> &'static str {
        match self {
            Phase::Init => "init",
            Phase::Tier1 => "tier1",
            Phase::Tier2 => "tier2",
            Phase::Writing => "writing",
            Phase::Done => "done",
        }
    }
}

/// §3.3 summary payload carried by the final `phase=done` record.
///
/// The orchestrator copies these fields into the audit log and the Rich
/// closing banner. `excluded_videos` is kept as a `Vec<String>` rather
/// than a count so the orchestrator can list them by id in the audit
/// trail without a second round-trip.
#[derive(Debug, Clone, Serialize)]
pub struct WorkerSummary {
    pub pairs_evaluated_tier1: u64,
    pub pairs_passed_tier1: u64,
    pub pairs_evaluated_tier2: u64,
    pub confidence_high: u64,
    pub confidence_medium: u64,
    pub confidence_low: u64,
    pub excluded_videos: Vec<String>,
}

/// In-phase tracking anchors. Reset whenever `emit` is called with a
/// phase different from the previous call's phase so ETA stays scoped
/// to the current phase's throughput.
struct PhaseAnchor {
    phase: Phase,
    started_at: std::time::Instant,
    done_at_start: u64,
}

/// Emits JSON-line progress records to a writer (stdout in production,
/// a buffer in tests).
///
/// The generic `W` parameter lets unit tests substitute `Vec<u8>` for
/// `Box<dyn Write + Send>`; both implement `Write` so the emit path is
/// identical. Throttling (e.g. "only emit every 1024 pairs") is the
/// *caller's* responsibility — this type writes whatever it is told to
/// write, which keeps the throttling policy with the loop that knows
/// per-phase pair sizes.
pub struct ProgressEmitter<W: Write + Send> {
    writer: W,
    run_id: String,
    anchor: Option<PhaseAnchor>,
}

impl ProgressEmitter<Box<dyn Write + Send>> {
    /// Convenience constructor used by the worker binary.
    ///
    /// Locks `std::io::stdout()` once at construction and boxes the
    /// guard behind `dyn Write` so the emitter can be stored as a
    /// long-lived field on the orchestration loop. Tests should prefer
    /// [`ProgressEmitter::with_writer`] with a `Vec<u8>` buffer.
    pub fn new(run_id: String) -> Self {
        // io::Stdout itself implements Write and internally synchronises
        // each write, so we can hand the orchestrator a Send writer
        // without smuggling a StdoutLock guard across threads — which
        // is the lifetime trap the task brief warned about.
        let writer: Box<dyn Write + Send> = Box::new(io::stdout());
        ProgressEmitter {
            writer,
            run_id,
            anchor: None,
        }
    }
}

impl<W: Write + Send> ProgressEmitter<W> {
    /// Test- and embedding-friendly constructor with an explicit writer.
    pub fn with_writer(run_id: String, writer: W) -> Self {
        ProgressEmitter {
            writer,
            run_id,
            anchor: None,
        }
    }

    /// Emit a §3.1 progress record. Caller controls throttling.
    ///
    /// Args:
    ///     phase: current worker phase; a transition resets ETA tracking.
    ///     done: in-phase pairs completed so far.
    ///     total: in-phase pairs planned (`0` allowed during `Init`
    ///         before tier-2 candidates are known, per §3.1).
    ///
    /// Returns:
    ///     `Ok(())` on success. Propagates any underlying writer error
    ///     so the caller can decide whether to abort the run.
    pub fn emit(&mut self, phase: Phase, done: u64, total: u64) -> io::Result<()> {
        let now = std::time::Instant::now();
        let eta_sec = self.update_anchor_and_eta(phase, done, total, now);
        let record = ProgressRecord {
            ts: iso8601_utc_now(),
            phase: phase.as_str(),
            done,
            total,
            eta_sec,
            run_id: self.run_id.clone(),
        };
        self.write_line(&record)
    }

    /// Emit a §3.2 recoverable-warning record.
    ///
    /// The record intentionally omits `done` / `total` / `eta_sec` so
    /// the orchestrator can branch on field presence rather than sniff
    /// a sentinel value (e.g. `done=0` would collide with the first
    /// tier-1 record). `phase` is still included so the warning can be
    /// attributed to a specific stage in the audit log.
    pub fn emit_warning(
        &mut self,
        phase: Phase,
        warning: &str,
        video_id: &str,
    ) -> io::Result<()> {
        let record = WarningRecord {
            ts: iso8601_utc_now(),
            phase: phase.as_str(),
            warning: warning.to_string(),
            video_id: video_id.to_string(),
            run_id: self.run_id.clone(),
        };
        self.write_line(&record)
    }

    /// Emit the §3.3 final summary line.
    ///
    /// `done`/`total` are derived from `summary.pairs_evaluated_tier1`
    /// so callers cannot accidentally desynchronise the progress
    /// counter from the summary it accompanies. `eta_sec` is always 0
    /// for the done record by contract.
    pub fn emit_done(&mut self, summary: WorkerSummary) -> io::Result<()> {
        let total = summary.pairs_evaluated_tier1;
        let record = DoneRecord {
            ts: iso8601_utc_now(),
            phase: Phase::Done.as_str(),
            done: total,
            total,
            eta_sec: 0.0,
            run_id: self.run_id.clone(),
            summary,
        };
        self.write_line(&record)
    }

    /// Update the in-phase anchor on a transition and compute ETA.
    ///
    /// Returns `0.0` whenever ETA is not yet measurable:
    /// * `Phase::Init` / `Phase::Done` by contract.
    /// * Fewer than one pair completed since the anchor was set.
    /// * `done >= total` (already finished — avoids negative ETA at the
    ///   exact moment the loop calls `emit(phase, total, total)`).
    fn update_anchor_and_eta(
        &mut self,
        phase: Phase,
        done: u64,
        total: u64,
        now: std::time::Instant,
    ) -> f64 {
        // Reset the anchor on a phase change so ETA reflects in-phase
        // throughput only. The very first call also takes this branch.
        let needs_reset = match &self.anchor {
            Some(a) => a.phase != phase,
            None => true,
        };
        if needs_reset {
            self.anchor = Some(PhaseAnchor {
                phase,
                started_at: now,
                done_at_start: done,
            });
        }
        if matches!(phase, Phase::Init | Phase::Done) || total == 0 || done >= total {
            return 0.0;
        }
        let anchor = self
            .anchor
            .as_ref()
            .expect("anchor was just set above; this branch is unreachable without one");
        let done_in_phase = done.saturating_sub(anchor.done_at_start);
        if done_in_phase == 0 {
            return 0.0;
        }
        let elapsed = now.duration_since(anchor.started_at).as_secs_f64();
        let avg_pair_time = elapsed / done_in_phase as f64;
        let remaining = total - done;
        let eta = remaining as f64 * avg_pair_time;
        // Three-decimal (ms) precision keeps the JSON readable for the
        // Rich progress bar while avoiding the floor-to-zero failure
        // mode that a one-decimal truncate would create on the very
        // first measurable emit (when `done` is small relative to
        // `total`, sub-100 ms phases would collapse to `0.0` and the
        // progress bar would look stalled). Truncation, not rounding,
        // per the task brief.
        (eta * 1000.0).trunc() / 1000.0
    }

    /// Write a single record + trailing `\n`, then flush so the
    /// orchestrator's line-buffered readline sees it immediately.
    fn write_line<S: Serialize>(&mut self, record: &S) -> io::Result<()> {
        // `to_writer` does not emit a trailing newline — we must add
        // one explicitly so each record occupies exactly one line, per
        // the contract's "한 줄당 한 JSON object" requirement (§3).
        serde_json::to_writer(&mut self.writer, record).map_err(io::Error::other)?;
        self.writer.write_all(b"\n")?;
        self.writer.flush()
    }
}

/// Wire-format ISO-8601 UTC timestamp with millisecond precision and
/// trailing `Z` (e.g. `2026-05-18T10:23:45.123Z`).
///
/// `SecondsFormat::Millis` matches the example in §3.1; `true` forces
/// `Z` instead of `+00:00`, which is the exact suffix the orchestrator
/// matches against in its readline parser.
fn iso8601_utc_now() -> String {
    Utc::now().to_rfc3339_opts(SecondsFormat::Millis, true)
}

/// Serializable §3.1 record.
///
/// Owns its string fields so the surrounding `emit` call can hand a
/// mutable borrow of `self.writer` to `serde_json::to_writer` while the
/// record (which previously borrowed `self.run_id`) is being serialised.
/// The alternative — splitting `&mut self` into disjoint borrows — would
/// leak the writer field name into every method signature.
#[derive(Serialize)]
struct ProgressRecord {
    ts: String,
    phase: &'static str,
    done: u64,
    total: u64,
    eta_sec: f64,
    run_id: String,
}

/// Serializable §3.2 warning record. Note the deliberate absence of
/// `done` / `total` / `eta_sec`.
#[derive(Serialize)]
struct WarningRecord {
    ts: String,
    phase: &'static str,
    warning: String,
    video_id: String,
    run_id: String,
}

/// Serializable §3.3 done summary record.
#[derive(Serialize)]
struct DoneRecord {
    ts: String,
    phase: &'static str,
    done: u64,
    total: u64,
    eta_sec: f64,
    run_id: String,
    summary: WorkerSummary,
}

#[cfg(test)]
mod tests {
    //! Unit tests for the §3 JSON-line contract.
    //!
    //! Each test writes into a `Vec<u8>` buffer and parses the resulting
    //! line(s) with `serde_json::Value` so the assertion exercises the
    //! exact bytes that would have gone to stdout — there is no
    //! intermediate strongly-typed deserialization that could hide a
    //! schema drift (e.g. an accidental field rename or omission).

    use super::*;
    use serde_json::Value;

    /// Helper: parse the writer buffer into one JSON `Value` per line.
    fn parse_lines(buf: &[u8]) -> Vec<Value> {
        std::str::from_utf8(buf)
            .expect("emitter output must be valid UTF-8")
            .lines()
            .map(|line| serde_json::from_str::<Value>(line).expect("each line must be JSON"))
            .collect()
    }

    #[test]
    fn test_emit_progress_writes_valid_json_line_with_required_fields() {
        // §3.1: ts, phase, done, total, eta_sec, run_id — all present,
        // each on its own line, terminated by '\n'.
        let buf: Vec<u8> = Vec::new();
        let mut emitter = ProgressEmitter::with_writer("run-abc".to_string(), buf);
        emitter
            .emit(Phase::Tier1, 100, 1000)
            .expect("emit must succeed against a Vec<u8> writer");

        let lines = parse_lines(&emitter.writer);
        assert_eq!(lines.len(), 1, "exactly one line per emit call");
        let obj = &lines[0];
        for field in ["ts", "phase", "done", "total", "eta_sec", "run_id"] {
            assert!(
                obj.get(field).is_some(),
                "missing required field `{}` in {}",
                field,
                obj
            );
        }
        assert!(obj["ts"].is_string(), "ts must be a JSON string");
        let ts = obj["ts"].as_str().unwrap();
        assert!(ts.ends_with('Z'), "ts must use trailing Z, got {}", ts);
        // `2026-05-19T10:23:45.123Z` — 24 chars, ms precision.
        assert_eq!(ts.len(), 24, "ts must be ms-precision ISO-8601, got {}", ts);
        assert_eq!(obj["done"].as_u64(), Some(100));
        assert_eq!(obj["total"].as_u64(), Some(1000));
        assert_eq!(obj["run_id"].as_str(), Some("run-abc"));
    }

    #[test]
    fn test_emit_phase_serialises_lowercase_strings() {
        // The contract enum lists `"tier1"` lowercase — `serde`'s
        // default enum rename ("Tier1") would silently break parsing.
        let buf: Vec<u8> = Vec::new();
        let mut emitter = ProgressEmitter::with_writer("r".to_string(), buf);
        for (variant, expected) in [
            (Phase::Init, "init"),
            (Phase::Tier1, "tier1"),
            (Phase::Tier2, "tier2"),
            (Phase::Writing, "writing"),
        ] {
            emitter.emit(variant, 0, 0).unwrap();
            let last = parse_lines(&emitter.writer).pop().unwrap();
            assert_eq!(
                last["phase"].as_str(),
                Some(expected),
                "phase serialised as {:?}, expected {:?}",
                last["phase"],
                expected
            );
        }
    }

    #[test]
    fn test_emit_done_carries_summary_object_with_all_seven_subfields() {
        // §3.3: the done record must include a `summary` object with
        // every counter the orchestrator reads into its audit log.
        let buf: Vec<u8> = Vec::new();
        let mut emitter = ProgressEmitter::with_writer("done-run".to_string(), buf);
        let summary = WorkerSummary {
            pairs_evaluated_tier1: 121225,
            pairs_passed_tier1: 3210,
            pairs_evaluated_tier2: 3210,
            confidence_high: 12,
            confidence_medium: 84,
            confidence_low: 318,
            excluded_videos: vec!["v1".to_string(), "v2".to_string()],
        };
        emitter.emit_done(summary).unwrap();

        let lines = parse_lines(&emitter.writer);
        let obj = &lines[0];
        assert_eq!(obj["phase"].as_str(), Some("done"));
        assert_eq!(obj["eta_sec"].as_f64(), Some(0.0));
        let s = obj.get("summary").expect("summary field must be present");
        for field in [
            "pairs_evaluated_tier1",
            "pairs_passed_tier1",
            "pairs_evaluated_tier2",
            "confidence_high",
            "confidence_medium",
            "confidence_low",
            "excluded_videos",
        ] {
            assert!(
                s.get(field).is_some(),
                "summary missing `{}`: {}",
                field,
                s
            );
        }
        assert_eq!(s["pairs_evaluated_tier1"].as_u64(), Some(121225));
        assert_eq!(
            s["excluded_videos"]
                .as_array()
                .map(|a| a.len()),
            Some(2)
        );
    }

    #[test]
    fn test_emit_warning_carries_warning_video_id_run_id_no_total() {
        // §3.2: warning records must NOT carry done/total/eta_sec.
        // The orchestrator branches on field presence to route the
        // record into its audit-log path instead of the progress-bar
        // path; sentinel values would cause silent misclassification.
        let buf: Vec<u8> = Vec::new();
        let mut emitter = ProgressEmitter::with_writer("warn-run".to_string(), buf);
        emitter
            .emit_warning(Phase::Tier1, "embedding_missing", "abc123")
            .unwrap();

        let lines = parse_lines(&emitter.writer);
        let obj = &lines[0];
        assert_eq!(obj["phase"].as_str(), Some("tier1"));
        assert_eq!(obj["warning"].as_str(), Some("embedding_missing"));
        assert_eq!(obj["video_id"].as_str(), Some("abc123"));
        assert_eq!(obj["run_id"].as_str(), Some("warn-run"));
        for forbidden in ["done", "total", "eta_sec"] {
            assert!(
                obj.get(forbidden).is_none(),
                "warning record must not carry `{}`, got {}",
                forbidden,
                obj
            );
        }
    }

    #[test]
    fn test_eta_zero_before_first_pair_completes_or_after_done() {
        // Init by contract emits eta_sec=0 regardless of done/total.
        // Done likewise. Also: the very first tier1 emit (done=0) has
        // no measurable throughput yet, so eta_sec must also be 0.
        let buf: Vec<u8> = Vec::new();
        let mut emitter = ProgressEmitter::with_writer("eta-run".to_string(), buf);

        emitter.emit(Phase::Init, 0, 0).unwrap();
        emitter.emit(Phase::Tier1, 0, 1000).unwrap();
        emitter
            .emit_done(WorkerSummary {
                pairs_evaluated_tier1: 1000,
                pairs_passed_tier1: 0,
                pairs_evaluated_tier2: 0,
                confidence_high: 0,
                confidence_medium: 0,
                confidence_low: 0,
                excluded_videos: vec![],
            })
            .unwrap();

        let lines = parse_lines(&emitter.writer);
        assert_eq!(lines.len(), 3);
        assert_eq!(lines[0]["eta_sec"].as_f64(), Some(0.0), "init eta != 0");
        assert_eq!(
            lines[1]["eta_sec"].as_f64(),
            Some(0.0),
            "first tier1 emit with done=0 eta != 0"
        );
        assert_eq!(lines[2]["eta_sec"].as_f64(), Some(0.0), "done eta != 0");
    }

    #[test]
    fn test_eta_computed_from_avg_pair_time_during_tier1() {
        // After two tier1 emits with a real elapsed wall-clock between
        // them, eta_sec must be strictly positive — proving the ETA
        // path was actually exercised, not short-circuited by the
        // init/done/zero-done fallback. We deliberately avoid asserting
        // a *specific* eta_sec value: that would couple the test to
        // wall-clock noise on shared CI runners. Proportionality
        // (positive, finite) is the load-bearing contract here.
        let buf: Vec<u8> = Vec::new();
        let mut emitter = ProgressEmitter::with_writer("eta-tier1".to_string(), buf);

        emitter.emit(Phase::Tier1, 0, 1000).unwrap();
        // ~10 ms is enough to be measurable and short enough not to
        // slow the suite. The anchor is `Instant::now()` taken inside
        // emit, so any elapsed time between the two calls yields a
        // positive throughput.
        std::thread::sleep(std::time::Duration::from_millis(10));
        emitter.emit(Phase::Tier1, 100, 1000).unwrap();

        let lines = parse_lines(&emitter.writer);
        assert_eq!(lines.len(), 2);
        let eta = lines[1]["eta_sec"]
            .as_f64()
            .expect("eta_sec must be a JSON number");
        assert!(
            eta > 0.0 && eta.is_finite(),
            "eta_sec must be positive and finite after measurable progress, got {}",
            eta
        );
    }

    #[test]
    fn test_phase_transition_resets_eta_anchor() {
        // Per the task spec: a phase change auto-resets the in-phase
        // tracking. After switching to tier2 with done=0, eta must be
        // 0 again even though tier1 had built up a throughput history.
        let buf: Vec<u8> = Vec::new();
        let mut emitter = ProgressEmitter::with_writer("anchor-run".to_string(), buf);

        emitter.emit(Phase::Tier1, 0, 1000).unwrap();
        std::thread::sleep(std::time::Duration::from_millis(5));
        emitter.emit(Phase::Tier1, 100, 1000).unwrap();
        emitter.emit(Phase::Tier2, 0, 500).unwrap();

        let lines = parse_lines(&emitter.writer);
        assert_eq!(
            lines[2]["eta_sec"].as_f64(),
            Some(0.0),
            "eta should reset to 0 at phase transition, got {}",
            lines[2]["eta_sec"]
        );
    }
}
