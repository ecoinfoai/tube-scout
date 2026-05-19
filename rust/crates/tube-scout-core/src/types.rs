//! Core type definitions for spec 019 reuse analysis worker.

use serde::{Deserialize, Serialize};

/// A department alias used to identify a department's video pool.
#[derive(Debug, Clone, PartialEq, Eq, Hash, Serialize, Deserialize)]
pub struct Department {
    pub alias: String,
}

/// A single video in a department's pool.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Video {
    pub video_id: String,
    pub ingested_at: Option<String>,
}

/// A canonical video-pair with the `a < b` invariant.
#[derive(Debug, Clone, PartialEq, Eq, Hash, Serialize, Deserialize)]
pub struct Pair {
    pub a: String,
    pub b: String,
}

impl Pair {
    /// Construct a `Pair`, normalizing so that `a < b`.
    ///
    /// # Panics
    ///
    /// Panics if `x == y`; a pair of identical video ids has no meaning
    /// in nC2 reuse comparison.
    pub fn new(x: String, y: String) -> Self {
        assert!(x != y, "Pair requires distinct video ids");
        if x < y {
            Pair { a: x, b: y }
        } else {
            Pair { a: y, b: x }
        }
    }
}

/// Run metadata for a single reuse analysis invocation.
///
/// Wire shape matches the `--run-meta` JSON the Python orchestrator
/// hands the worker on stdin (worker-protocol.md §2).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct RunMeta {
    pub run_id: String,
    pub department: String,
    /// Either `"full"` (every nC2 pair) or `"incremental"` (K×N + K-nC2
    /// over the new-video subset). Any other value is rejected at the
    /// CLI boundary.
    pub mode: String,
    /// ISO-8601 UTC cutoff for incremental mode (`"2026-05-10T00:00:00Z"`).
    /// `None` in full mode; required when `mode == "incremental"`.
    pub since_ts: Option<String>,
    /// Tier-1 cosine pass threshold in `[0.0, 1.0]`.
    pub cosine_threshold: f64,
    /// Tier-1 chromaprint hamming pass threshold (bits, `>= 0`).
    pub fp_distance_threshold: i64,
}

/// Progress reporting phase emitted on the worker's stdout JSON line stream.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum ProgressPhase {
    Init,
    Tier1,
    Tier2,
    Writing,
    Done,
}

/// Confidence label assigned to a candidate reuse pair after Tier 2 evidence.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum ConfidenceLabel {
    High,
    Medium,
    Low,
}

impl ConfidenceLabel {
    /// Lowercase wire-format string matching `comparison_results.confidence`
    /// values per data-model.md §"Comparison Result". Mirrors the
    /// `serde(rename_all = "lowercase")` representation so callers
    /// writing directly to SQLite (which does not go through serde) get
    /// byte-identical column values to a JSON round-trip.
    pub fn as_str(&self) -> &'static str {
        match self {
            ConfidenceLabel::High => "high",
            ConfidenceLabel::Medium => "medium",
            ConfidenceLabel::Low => "low",
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_pair_normalizes_when_a_less_than_b() {
        let p = Pair::new("aaa".to_string(), "bbb".to_string());
        assert_eq!(p.a, "aaa");
        assert_eq!(p.b, "bbb");
    }

    #[test]
    fn test_pair_normalizes_when_a_greater_than_b() {
        let p = Pair::new("zzz".to_string(), "aaa".to_string());
        assert_eq!(p.a, "aaa");
        assert_eq!(p.b, "zzz");
    }

    #[test]
    #[should_panic]
    fn test_pair_rejects_equal_ids() {
        // T025 may panic or return Err. If it returns Err, this test
        // will be revisited; for the RED signal, the unresolved Pair
        // name is sufficient.
        let _ = Pair::new("vid".to_string(), "vid".to_string());
    }

    #[test]
    fn test_run_meta_serde_roundtrip_full_mode() {
        let meta = RunMeta {
            run_id: "run-2026-05-18-001".to_string(),
            department: "computer-science".to_string(),
            mode: "full".to_string(),
            since_ts: None,
            cosine_threshold: 0.85,
            fp_distance_threshold: 12,
        };
        let json = serde_json::to_string(&meta).expect("serialize RunMeta");
        let back: RunMeta = serde_json::from_str(&json).expect("deserialize RunMeta");
        assert_eq!(back.run_id, meta.run_id);
        assert_eq!(back.department, meta.department);
        assert_eq!(back.mode, meta.mode);
        assert_eq!(back.since_ts, meta.since_ts);
        assert_eq!(back.cosine_threshold, meta.cosine_threshold);
        assert_eq!(back.fp_distance_threshold, meta.fp_distance_threshold);
    }

    #[test]
    fn test_run_meta_serde_roundtrip_incremental_mode() {
        let meta = RunMeta {
            run_id: "run-2026-05-18-002".to_string(),
            department: "nursing".to_string(),
            mode: "incremental".to_string(),
            since_ts: Some("2026-05-10T00:00:00Z".to_string()),
            cosine_threshold: 0.90,
            fp_distance_threshold: 8,
        };
        let json = serde_json::to_string(&meta).expect("serialize RunMeta");
        let back: RunMeta = serde_json::from_str(&json).expect("deserialize RunMeta");
        assert_eq!(back.since_ts, Some("2026-05-10T00:00:00Z".to_string()));
        assert_eq!(back.mode, "incremental");
        assert_eq!(back.cosine_threshold, 0.90);
    }

    #[test]
    fn test_run_meta_clone_and_debug() {
        let meta = RunMeta {
            run_id: "run-x".to_string(),
            department: "dx".to_string(),
            mode: "full".to_string(),
            since_ts: None,
            cosine_threshold: 0.80,
            fp_distance_threshold: 10,
        };
        let cloned = meta.clone();
        assert_eq!(cloned.run_id, meta.run_id);
        let dbg = format!("{:?}", meta);
        assert!(dbg.contains("run-x"));
    }

    #[test]
    fn test_progress_phase_serde_lowercase() {
        assert_eq!(
            serde_json::to_string(&ProgressPhase::Init).expect("ser init"),
            "\"init\""
        );
        assert_eq!(
            serde_json::to_string(&ProgressPhase::Tier1).expect("ser tier1"),
            "\"tier1\""
        );
        assert_eq!(
            serde_json::to_string(&ProgressPhase::Tier2).expect("ser tier2"),
            "\"tier2\""
        );
        assert_eq!(
            serde_json::to_string(&ProgressPhase::Writing).expect("ser writing"),
            "\"writing\""
        );
        assert_eq!(
            serde_json::to_string(&ProgressPhase::Done).expect("ser done"),
            "\"done\""
        );
    }

    #[test]
    fn test_confidence_label_serde_lowercase() {
        assert_eq!(
            serde_json::to_string(&ConfidenceLabel::High).expect("ser high"),
            "\"high\""
        );
        assert_eq!(
            serde_json::to_string(&ConfidenceLabel::Medium).expect("ser medium"),
            "\"medium\""
        );
        assert_eq!(
            serde_json::to_string(&ConfidenceLabel::Low).expect("ser low"),
            "\"low\""
        );
    }

    #[test]
    fn test_confidence_label_as_str_matches_wire_format() {
        // Pins the SQLite column-value mapping (comparison_results.confidence)
        // to the same lowercase strings the serde representation produces.
        // Any divergence would surface as a silent data-shape regression
        // for downstream readers (Python orchestrator, audit log).
        assert_eq!(ConfidenceLabel::High.as_str(), "high");
        assert_eq!(ConfidenceLabel::Medium.as_str(), "medium");
        assert_eq!(ConfidenceLabel::Low.as_str(), "low");
    }
}
