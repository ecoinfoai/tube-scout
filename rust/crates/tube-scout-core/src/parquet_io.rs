//! Read-only Parquet I/O helpers for spec 019 reuse analysis.
//!
//! T028 ships the RED unit tests against the surface the T029 GREEN step
//! will introduce here:
//!
//! * [`EmbeddingsMatrix`] — the loaded embedding pool: a parallel
//!   `Vec<String>` of `video_id` values and an `ndarray::Array2<f32>`
//!   of shape `(n_videos, embedding_dim)`.
//! * [`load_embeddings`] — read the spec 011 embeddings Parquet file
//!   (`02_analyze/content/embeddings.parquet`, schema
//!   `video_id: Utf8`, `embedding: List<Float64>`) into an
//!   `EmbeddingsMatrix`. The loader casts Float64 → Float32 because
//!   spec 019 tier-1 cosine-cull runs in f32 to halve memory pressure
//!   for the n=K×N nC2 matrix (research.md §"tier-1 cosine matrix
//!   dtype").
//!
//! The test module below is intentionally written against undefined
//! names; cargo emits unresolved-import / unresolved-name errors which
//! satisfies the TDD RED signal for T028. T029 will introduce the
//! `EmbeddingsMatrix` struct and `load_embeddings` function in this
//! file.

#[cfg(test)]
mod tests {
    use std::path::{Path, PathBuf};

    use crate::parquet_io::{load_embeddings, EmbeddingsMatrix};

    /// Path to the 3-row × 4-dim fixture written by the T028 Python
    /// bootstrap (polars `write_parquet`, schema `video_id: Utf8`,
    /// `embedding: List(Float64)`).
    fn fixture_path() -> PathBuf {
        Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("tests")
            .join("fixtures")
            .join("embeddings_mini.parquet")
    }

    #[test]
    fn test_load_embeddings_returns_three_videos() {
        let path = fixture_path();
        let loaded: EmbeddingsMatrix =
            load_embeddings(&path).expect("load_embeddings should succeed on the fixture");
        assert_eq!(
            loaded.video_ids,
            vec![
                "vid_a".to_string(),
                "vid_b".to_string(),
                "vid_c".to_string(),
            ],
            "load_embeddings must preserve fixture row order"
        );
    }

    #[test]
    fn test_load_embeddings_matrix_shape_is_3x4() {
        let path = fixture_path();
        let loaded =
            load_embeddings(&path).expect("load_embeddings should succeed on the fixture");
        assert_eq!(
            loaded.matrix.dim(),
            (3, 4),
            "load_embeddings must yield an Array2 of shape (n_videos, embedding_dim)"
        );
    }

    #[test]
    fn test_load_embeddings_first_row_matches_fixture() {
        let path = fixture_path();
        let loaded =
            load_embeddings(&path).expect("load_embeddings should succeed on the fixture");
        let eps = 1e-5_f32;
        assert!(
            (loaded.matrix[[0, 0]] - 0.1_f32).abs() < eps,
            "matrix[0,0] must be 0.1 (fixture vid_a[0]); got {}",
            loaded.matrix[[0, 0]]
        );
        assert!(
            (loaded.matrix[[0, 3]] - 0.4_f32).abs() < eps,
            "matrix[0,3] must be 0.4 (fixture vid_a[3]); got {}",
            loaded.matrix[[0, 3]]
        );
    }

    #[test]
    fn test_load_embeddings_returns_err_on_missing_file() {
        let bogus = PathBuf::from("/nonexistent_dir_T028/does/not/exist/embeddings.parquet");
        let result = load_embeddings(&bogus);
        assert!(
            result.is_err(),
            "load_embeddings on a missing file must return Err, got Ok"
        );
    }
}
