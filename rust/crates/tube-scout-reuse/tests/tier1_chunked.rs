//! Spec 023 §R-1 / FR-A-6: tier1 cosine GEMM consumes the new chunked
//! Parquet schema and emits the *max cosine cell* per video pair.
//!
//! The fixture asserts:
//!   1. Two videos with 3 + 2 chunks where exactly one cross-chunk cell
//!      hits cosine 1.0 → `tier1::run_chunked` reports
//!      `cosine_score = Some(1.0)`.
//!   2. A naive centroid-cosine baseline against the same fixture would
//!      yield strictly lower than 1.0, proving the max-pool contract is
//!      observable (a single-vector tier1 path would *not* pass the
//!      same fixture).
//!
//! Spec reference:
//!   - `specs/023-reuse-algorithm-trust/contracts/embeddings_parquet.md` §4
//!   - `specs/023-reuse-algorithm-trust/research.md` §R-1

use std::collections::HashMap;

use ndarray::Array2;

use tube_scout_core::parquet_io::ChunkedEmbeddings;
use tube_scout_core::types::Pair;
use tube_scout_reuse::tier1;

/// Build a chunked embeddings fixture for the max-pool acceptance test.
///
/// Layout (4-dim vectors for legibility):
///   vid_a → 3 chunks: noise, target, noise
///   vid_b → 2 chunks: target, noise
/// The *target* chunk on each side is `[1, 0, 0, 0]`, so cosine of
/// `vid_a[1]` vs `vid_b[0]` = 1.0 — the max over the 3×2 = 6 cell grid.
fn build_fixture() -> ChunkedEmbeddings {
    // Row 0 = vid_a chunk 0 (orthogonal noise on dim 2)
    // Row 1 = vid_a chunk 1 (target on dim 0)
    // Row 2 = vid_a chunk 2 (orthogonal noise on dim 3)
    // Row 3 = vid_b chunk 0 (target on dim 0)
    // Row 4 = vid_b chunk 1 (orthogonal noise on dim 1)
    #[rustfmt::skip]
    let flat: Vec<f32> = vec![
        0.0, 0.0, 1.0, 0.0,   // vid_a c0
        1.0, 0.0, 0.0, 0.0,   // vid_a c1 (target)
        0.0, 0.0, 0.0, 1.0,   // vid_a c2
        1.0, 0.0, 0.0, 0.0,   // vid_b c0 (target)
        0.0, 1.0, 0.0, 0.0,   // vid_b c1
    ];
    let matrix = Array2::from_shape_vec((5, 4), flat).expect("test fixture shape");
    ChunkedEmbeddings {
        video_ids: vec!["vid_a".to_string(), "vid_b".to_string()],
        video_ranges: vec![(0, 3), (3, 5)],
        matrix,
    }
}

#[test]
fn test_max_cosine_across_chunks() {
    let chunked = build_fixture();
    let fingerprints: HashMap<String, Vec<u8>> = HashMap::new();
    let pairs = vec![Pair::new("vid_a".to_string(), "vid_b".to_string())];

    let evaluations = tier1::run_chunked(
        pairs,
        &chunked,
        &fingerprints,
        0.55,
        50,
        |_p| {},
    )
    .expect("tier1::run_chunked must not error on a valid fixture");

    assert_eq!(
        evaluations.len(),
        1,
        "tier1 must emit one evaluation per pair (FR-015)"
    );
    let eval = &evaluations[0];
    let cosine = eval.cosine_score.expect("cosine signal must be present");
    let eps = 1e-5_f32;
    assert!(
        (cosine - 1.0_f32).abs() < eps,
        "max cosine cell across chunks should be 1.0, got {}",
        cosine
    );
    assert!(eval.passed, "max-pool hit on target cell must pass tier1");

    // Centroid-cosine baseline — pin the max-pool contract by showing
    // the *single-vector* alternative would not reach 1.0 on the same
    // fixture.
    let centroid_a = {
        let mut c = [0.0_f32; 4];
        for i in 0..3 {
            for j in 0..4 {
                c[j] += chunked.matrix[[i, j]];
            }
        }
        // Normalise.
        let norm: f32 = c.iter().map(|v| v * v).sum::<f32>().sqrt();
        c.iter().map(|v| v / norm).collect::<Vec<f32>>()
    };
    let centroid_b = {
        let mut c = [0.0_f32; 4];
        for i in 3..5 {
            for j in 0..4 {
                c[j] += chunked.matrix[[i, j]];
            }
        }
        let norm: f32 = c.iter().map(|v| v * v).sum::<f32>().sqrt();
        c.iter().map(|v| v / norm).collect::<Vec<f32>>()
    };
    let centroid_cosine: f32 =
        centroid_a.iter().zip(centroid_b.iter()).map(|(x, y)| x * y).sum();
    assert!(
        centroid_cosine < 0.9_f32,
        "centroid-cosine baseline must be strictly below 1.0 to prove \
         the max-pool contract is observable; got {}",
        centroid_cosine
    );
}
