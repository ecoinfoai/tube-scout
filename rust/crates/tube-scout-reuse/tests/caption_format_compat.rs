//! Spec 023 closure carry-over — caption JSON format compatibility.
//!
//! The Rust worker's caption loader must accept BOTH:
//!
//! 1. The legacy `Vec<CaptionSegment>` top-level array (integration test
//!    fixtures + the spec 013 design sketch).
//! 2. The production ASR writer's object form
//!    `{video_id, source, language, duration, segments: [...]}` produced
//!    by `services/asr.py::transcribe` line 671.
//!
//! Operator transcripts landed before spec 023 use shape (2); the Rust
//! worker prior to this commit silently rejected them and tier 2 fell
//! back to fingerprint-only scoring → AND-policy → score=0 → every pair
//! classed as Low even on identical lectures.

use tube_scout_reuse::tier2::CaptionSegment;

#[test]
fn parses_legacy_top_level_array_form() {
    let raw = r#"[
        {"start_sec": 0.0, "end_sec": 1.5, "text": "hello"},
        {"start_sec": 1.5, "end_sec": 3.0, "text": "world"}
    ]"#;
    let parsed: Vec<CaptionSegment> = serde_json::from_str(raw).expect("legacy form must parse");
    assert_eq!(parsed.len(), 2);
    assert_eq!(parsed[0].text, "hello");
    assert_eq!(parsed[0].start_sec, 0.0);
}

#[test]
fn parses_production_asr_writer_segment_via_alias() {
    // The production ASR writer emits {start, end, text, ...} not
    // {start_sec, end_sec, text}. The serde alias keeps the loader
    // compatible without re-encoding every transcript.
    let raw = r#"{
        "start": 1.78,
        "end": 7.2,
        "text": "first segment"
    }"#;
    let parsed: CaptionSegment = serde_json::from_str(raw).expect("ASR writer form must parse");
    assert_eq!(parsed.start_sec, 1.78);
    assert_eq!(parsed.end_sec, 7.2);
    assert_eq!(parsed.text, "first segment");
}

#[test]
fn parses_production_asr_writer_object_wrapper() {
    // Full object-form transcript as written by services/asr.py::transcribe.
    // The Rust loader's fallback path must recognise the {segments: [...]}
    // wrapper and harvest the inner array.
    let raw = r#"{
        "video_id": "abc123",
        "source": "asr:faster-whisper:large-v3:int8_float16",
        "language": "ko",
        "duration": 100.0,
        "segments": [
            {"start": 0.0, "end": 1.5, "text": "hello"},
            {"start": 1.5, "end": 3.0, "text": "world"}
        ]
    }"#;
    // We mirror the loader's fallback by parsing into a wrapper struct.
    #[derive(serde::Deserialize)]
    struct Doc {
        segments: Vec<CaptionSegment>,
    }
    let doc: Doc = serde_json::from_str(raw).expect("wrapper form must parse");
    assert_eq!(doc.segments.len(), 2);
    assert_eq!(doc.segments[0].text, "hello");
    assert_eq!(doc.segments[1].start_sec, 1.5);
}
