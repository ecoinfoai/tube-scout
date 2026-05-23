//! Spec 023 §R-1 / FR-A-6: tier1 cosine GEMM must consume the new
//! *영상 × chunk* multi-row Parquet schema and emit the *max cosine
//! cell* per video pair (not the single-vector cosine pre-spec-023).
//!
//! Architectural status (Phase 3-A): **deferred to Phase 3-B**.
//!
//! The current `tier1::run` API takes a flat
//! [`tube_scout_core::parquet_io::EmbeddingsMatrix`] (one row per video)
//! and computes a single NxN cosine matrix in one `Array2::dot` call.
//! Migrating to chunked input requires:
//!
//!   1. A new chunked-schema loader in `tube_scout_core::parquet_io`
//!      (`(video_id, chunk_index, vector)` multi-row tables).
//!   2. A new `tier1::run` signature that accepts a chunk pool keyed by
//!      `video_id` and performs per-pair max-pooling over
//!      `|chunks_a| × |chunks_b|` cosine cells.
//!   3. Rewiring all `main.rs` callers + the two existing tier1 fixture
//!      builders (`tests/multicore_utilization.rs`,
//!      `tests/tier1_exhaustive.rs`).
//!
//! That is roughly 200+ lines of Rust touching four files and is well
//! beyond the surgical-fix surface of Phase 3-A. Per the Phase 3-A
//! delivery contract, the test is committed as `#[ignore]` to document
//! the target behaviour for the Phase 3-B implementer; `cargo test -p
//! tube-scout-reuse` PASSes with the test skipped, and `cargo test -p
//! tube-scout-reuse -- --ignored` exercises the (currently unbuilt)
//! chunked path.
//!
//! Spec reference:
//! - `specs/023-reuse-algorithm-trust/contracts/embeddings_parquet.md` §4
//! - `specs/023-reuse-algorithm-trust/research.md` §R-1
//!
//! When Phase 3-B lands the chunked-input API the body of
//! [`test_max_cosine_across_chunks`] below should be filled in against
//! the new signature and `#[ignore]` removed.

/// Acceptance test for the chunked-tier1 max-cosine semantics.
///
/// Target behaviour (post-Phase-3-B):
///   - Video A: 3 chunks, with the second chunk's vector equal to
///     `[1, 0, 0, 0]` after L2 normalisation.
///   - Video B: 2 chunks, with the first chunk's vector equal to
///     `[1, 0, 0, 0]` after L2 normalisation; the other chunks are
///     orthogonal noise.
///   - Expected per-pair cosine signal = `1.0` (matched cell), even
///     though the *single-vector* cosine (e.g. centroid of chunks)
///     would be smaller.
///
/// Phase 3-A leaves the body as a placeholder so the file compiles
/// and the deferred work is visible to anyone running the suite.
#[test]
#[ignore = "Phase 3-B: requires chunked-Parquet loader + tier1::run signature change"]
fn test_max_cosine_across_chunks() {
    // Phase 3-B TODO:
    //   1. Build a chunked embedding pool fixture (3 chunks for vid_a,
    //      2 chunks for vid_b) where exactly one cross-chunk cell hits
    //      cosine 1.0 and the rest are near-zero.
    //   2. Call the chunked `tier1::run` (new signature) and assert the
    //      returned `cosine_score` for `(vid_a, vid_b)` equals 1.0,
    //      proving max-pooling across the |Na| × |Nb| chunk grid.
    //   3. Assert a single-vector (centroid) baseline would have
    //      yielded a lower score, pinning the max-pool contract.
    panic!("Phase 3-B implementer: fill this test against the chunked tier1 API");
}
