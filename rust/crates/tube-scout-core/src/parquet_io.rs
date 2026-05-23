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
//! The test module below was authored in T028 against the surface
//! introduced here in T029.

use std::fs::File;
use std::path::Path;

use anyhow::{anyhow, Context, Result};
use arrow::array::{
    Array, ArrayRef, Float32Array, Float64Array, Int32Array, LargeListArray, LargeStringArray,
    ListArray, StringArray,
};
use ndarray::Array2;
use parquet::arrow::arrow_reader::ParquetRecordBatchReaderBuilder;

/// Embeddings pool loaded from a spec 011 `embeddings.parquet` file.
///
/// `video_ids[i]` corresponds to row `i` of `matrix`. `matrix` has shape
/// `(n_videos, embedding_dim)` and is stored in `f32` even when the
/// source Parquet column is `Float64`, to halve the memory footprint of
/// the tier-1 cosine-cull matrix (spec 019 research.md §"tier-1 cosine
/// matrix dtype").
#[derive(Debug, Clone)]
pub struct EmbeddingsMatrix {
    pub video_ids: Vec<String>,
    pub matrix: Array2<f32>,
}

/// Polars writes string columns as `Utf8` or `LargeUtf8` depending on
/// version and chunking; this enum abstracts over both layouts at the
/// boundary so the rest of the loader stays a single code path.
enum StringAccessor<'a> {
    Small(&'a StringArray),
    Large(&'a LargeStringArray),
}

impl<'a> StringAccessor<'a> {
    fn try_new(col: &'a ArrayRef) -> Result<Self> {
        if let Some(s) = col.as_any().downcast_ref::<StringArray>() {
            return Ok(StringAccessor::Small(s));
        }
        if let Some(s) = col.as_any().downcast_ref::<LargeStringArray>() {
            return Ok(StringAccessor::Large(s));
        }
        Err(anyhow!(
            "video_id has unsupported Arrow type {:?} (expected Utf8 or LargeUtf8)",
            col.data_type()
        ))
    }

    fn is_null(&self, i: usize) -> bool {
        match self {
            StringAccessor::Small(s) => s.is_null(i),
            StringAccessor::Large(s) => s.is_null(i),
        }
    }

    fn value(&self, i: usize) -> &str {
        match self {
            StringAccessor::Small(s) => s.value(i),
            StringAccessor::Large(s) => s.value(i),
        }
    }
}

/// Mirrors `StringAccessor` for `List` vs `LargeList` embedding columns
/// (polars emits `LargeList<Float64>` for `List(Float64)` schemas).
enum ListAccessor<'a> {
    Small(&'a ListArray),
    Large(&'a LargeListArray),
}

impl<'a> ListAccessor<'a> {
    fn try_new(col: &'a ArrayRef) -> Result<Self> {
        if let Some(l) = col.as_any().downcast_ref::<ListArray>() {
            return Ok(ListAccessor::Small(l));
        }
        if let Some(l) = col.as_any().downcast_ref::<LargeListArray>() {
            return Ok(ListAccessor::Large(l));
        }
        Err(anyhow!(
            "embedding has unsupported Arrow type {:?} (expected List or LargeList)",
            col.data_type()
        ))
    }

    fn is_null(&self, i: usize) -> bool {
        match self {
            ListAccessor::Small(l) => l.is_null(i),
            ListAccessor::Large(l) => l.is_null(i),
        }
    }

    fn value(&self, i: usize) -> ArrayRef {
        match self {
            ListAccessor::Small(l) => l.value(i),
            ListAccessor::Large(l) => l.value(i),
        }
    }
}

/// Load the spec 011 embeddings Parquet pool from disk.
///
/// Reads the file at `path` and returns the `video_id` column as a
/// `Vec<String>` paired with the `embedding` column re-shaped into an
/// `Array2<f32>` of shape `(n_videos, embedding_dim)`. The loader
/// casts `Float64` payloads to `f32`; mixed embedding lengths within
/// the same file are rejected.
///
/// # Arguments
///
/// * `path` - Filesystem path to a Parquet file with schema
///   `video_id: Utf8, embedding: List<Float64>`.
///
/// # Returns
///
/// An [`EmbeddingsMatrix`] on success.
///
/// # Errors
///
/// Returns `Err` when the file cannot be opened, when the Parquet
/// reader cannot be constructed, when an expected column is missing or
/// has the wrong Arrow type, when any embedding row contains a null,
/// or when embedding rows disagree on dimensionality.
pub fn load_embeddings(path: &Path) -> Result<EmbeddingsMatrix> {
    let file = File::open(path)
        .with_context(|| format!("opening embeddings parquet at {}", path.display()))?;
    let builder = ParquetRecordBatchReaderBuilder::try_new(file)
        .context("constructing ParquetRecordBatchReaderBuilder")?;
    let reader = builder.build().context("building parquet record reader")?;

    let mut video_ids: Vec<String> = Vec::new();
    let mut rows: Vec<Vec<f32>> = Vec::new();
    let mut dim: Option<usize> = None;

    for batch in reader {
        let batch = batch.context("reading parquet record batch")?;
        let vid_col_any = batch
            .column_by_name("video_id")
            .ok_or_else(|| anyhow!("missing video_id column"))?;
        let emb_col_any = batch
            .column_by_name("embedding")
            .ok_or_else(|| anyhow!("missing embedding column"))?;

        let vid_accessor = StringAccessor::try_new(vid_col_any)?;
        let emb_accessor = ListAccessor::try_new(emb_col_any)?;

        for i in 0..batch.num_rows() {
            if vid_accessor.is_null(i) {
                return Err(anyhow!("video_id is null at row {}", i));
            }
            if emb_accessor.is_null(i) {
                return Err(anyhow!("embedding is null at row {}", i));
            }
            video_ids.push(vid_accessor.value(i).to_string());

            let inner = emb_accessor.value(i);
            let inner_f64 = inner
                .as_any()
                .downcast_ref::<Float64Array>()
                .ok_or_else(|| anyhow!("embedding inner array is not Float64Array"))?;

            let mut row: Vec<f32> = Vec::with_capacity(inner_f64.len());
            for j in 0..inner_f64.len() {
                if inner_f64.is_null(j) {
                    return Err(anyhow!(
                        "embedding contains null at row {} position {}",
                        i,
                        j
                    ));
                }
                row.push(inner_f64.value(j) as f32);
            }

            match dim {
                None => dim = Some(row.len()),
                Some(d) if d == row.len() => {}
                Some(d) => {
                    return Err(anyhow!(
                        "embedding dim mismatch at row {}: got {} expected {}",
                        i,
                        row.len(),
                        d
                    ));
                }
            }
            rows.push(row);
        }
    }

    let n = rows.len();
    let dim = dim.unwrap_or(0);
    let mut flat: Vec<f32> = Vec::with_capacity(n * dim);
    for r in rows {
        flat.extend(r);
    }
    let matrix = Array2::from_shape_vec((n, dim), flat)
        .context("reshaping flat embedding buffer into Array2")?;

    Ok(EmbeddingsMatrix { video_ids, matrix })
}

// ---------------------------------------------------------------------------
// Spec 023 R-1 — chunked embeddings (영상 × chunk_index) multi-row schema
// ---------------------------------------------------------------------------

/// Chunked embeddings pool — spec 023 R-1.
///
/// Replaces the spec 011 `(video_id, vector)` 1-row-per-video table with a
/// `(video_id, chunk_index, vector)` multi-row table so the tier 1 cosine
/// signal can max-pool across the `|Na| × |Nb|` chunk grid per pair.
///
/// The struct owns the underlying chunk vectors flat in `matrix` (row =
/// chunk, col = embedding dim) and a parallel `chunk_video` slice that
/// maps each row to its owning `video_id`. Per-video chunk row ranges
/// are precomputed in `video_ranges` for O(1) lookup during tier 1.
#[derive(Debug, Clone)]
pub struct ChunkedEmbeddings {
    /// Unique video ids in insertion order.
    pub video_ids: Vec<String>,
    /// (start, end) row range into `matrix` for each `video_ids[i]`.
    pub video_ranges: Vec<(usize, usize)>,
    /// Flat matrix of shape `(total_chunks, embedding_dim)`, f32.
    pub matrix: Array2<f32>,
}

impl ChunkedEmbeddings {
    /// Return the row range `[start, end)` for the supplied `video_id`,
    /// or `None` when the video is absent from the pool.
    pub fn range_for(&self, video_id: &str) -> Option<(usize, usize)> {
        self.video_ids
            .iter()
            .position(|v| v == video_id)
            .map(|i| self.video_ranges[i])
    }

    /// Iterate over the chunk rows for `video_id` (one `&[f32]` per chunk).
    pub fn chunks_for<'a>(
        &'a self,
        video_id: &str,
    ) -> impl Iterator<Item = ndarray::ArrayView1<'a, f32>> + 'a {
        let range = self.range_for(video_id);
        let m = &self.matrix;
        let it = range.into_iter().flat_map(move |(s, e)| {
            (s..e).map(move |row_idx| m.row(row_idx))
        });
        it
    }
}

/// Load a spec 023 chunked embeddings Parquet file (R-1).
///
/// Expected schema: `video_id: Utf8`, `chunk_index: Int32`,
/// `chunk_start_token: Int32`, `chunk_end_token: Int32`,
/// `vector: List<Float32>`. The loader also accepts `List<Float64>`
/// payloads (down-casts to f32) so the path stays compatible with
/// Parquet files written by older polars releases.
///
/// Returns:
///     A populated [`ChunkedEmbeddings`].
///
/// Errors:
///     Returns `Err` when the file cannot be opened, when required
///     columns are missing, when vector rows disagree on dimensionality,
///     or when any row has a null payload.
pub fn load_chunked_embeddings(path: &Path) -> Result<ChunkedEmbeddings> {
    let file = File::open(path)
        .with_context(|| format!("opening chunked embeddings parquet at {}", path.display()))?;
    let builder = ParquetRecordBatchReaderBuilder::try_new(file)
        .context("constructing ParquetRecordBatchReaderBuilder")?;
    let reader = builder.build().context("building parquet record reader")?;

    // Streaming accumulator. Per row we collect (video_id, chunk_index,
    // vector). We then sort by (video_id_insertion_order, chunk_index)
    // and pack into the flat matrix.
    let mut tuples: Vec<(String, i32, Vec<f32>)> = Vec::new();
    let mut dim: Option<usize> = None;

    for batch in reader {
        let batch = batch.context("reading parquet record batch")?;
        let vid_col = batch
            .column_by_name("video_id")
            .ok_or_else(|| anyhow!("missing video_id column"))?;
        let chunk_idx_col = batch
            .column_by_name("chunk_index")
            .ok_or_else(|| anyhow!("missing chunk_index column"))?;
        let vec_col = batch
            .column_by_name("vector")
            .ok_or_else(|| anyhow!("missing vector column"))?;

        let vid_accessor = StringAccessor::try_new(vid_col)?;
        let vec_accessor = ListAccessor::try_new(vec_col)?;
        let chunk_idx = chunk_idx_col
            .as_any()
            .downcast_ref::<Int32Array>()
            .ok_or_else(|| anyhow!("chunk_index is not Int32"))?;

        for i in 0..batch.num_rows() {
            if vid_accessor.is_null(i) {
                return Err(anyhow!("video_id is null at row {}", i));
            }
            if chunk_idx.is_null(i) {
                return Err(anyhow!("chunk_index is null at row {}", i));
            }
            if vec_accessor.is_null(i) {
                return Err(anyhow!("vector is null at row {}", i));
            }
            let inner = vec_accessor.value(i);
            let row: Vec<f32> = if let Some(f32_arr) =
                inner.as_any().downcast_ref::<Float32Array>()
            {
                (0..f32_arr.len()).map(|j| f32_arr.value(j)).collect()
            } else if let Some(f64_arr) =
                inner.as_any().downcast_ref::<Float64Array>()
            {
                (0..f64_arr.len())
                    .map(|j| f64_arr.value(j) as f32)
                    .collect()
            } else {
                return Err(anyhow!(
                    "vector inner array has unsupported type {:?} \
                     (expected Float32Array or Float64Array)",
                    inner.data_type()
                ));
            };
            match dim {
                None => dim = Some(row.len()),
                Some(d) if d == row.len() => {}
                Some(d) => {
                    return Err(anyhow!(
                        "vector dim mismatch at row {}: got {} expected {}",
                        i,
                        row.len(),
                        d
                    ));
                }
            }
            tuples.push((
                vid_accessor.value(i).to_string(),
                chunk_idx.value(i),
                row,
            ));
        }
    }

    let dim = dim.unwrap_or(0);

    // Group rows by video_id preserving first-appearance order, then
    // sort each group by chunk_index so the per-video row range is
    // sequential.
    let mut video_ids: Vec<String> = Vec::new();
    let mut groups: std::collections::HashMap<String, Vec<(i32, Vec<f32>)>> =
        std::collections::HashMap::new();
    for (vid, ci, vec) in tuples {
        if !groups.contains_key(&vid) {
            video_ids.push(vid.clone());
        }
        groups
            .entry(vid)
            .or_insert_with(Vec::new)
            .push((ci, vec));
    }

    let mut video_ranges: Vec<(usize, usize)> = Vec::with_capacity(video_ids.len());
    let mut flat: Vec<f32> = Vec::new();
    let mut cursor: usize = 0;
    for vid in &video_ids {
        let mut chunks = groups
            .remove(vid)
            .expect("group guaranteed to exist per construction");
        chunks.sort_by_key(|(ci, _)| *ci);
        let start = cursor;
        for (_ci, vec) in chunks {
            flat.extend(vec);
            cursor += 1;
        }
        let end = cursor;
        video_ranges.push((start, end));
    }

    let n_rows = cursor;
    let matrix = Array2::from_shape_vec((n_rows, dim), flat)
        .context("reshaping chunked flat buffer into Array2")?;

    Ok(ChunkedEmbeddings {
        video_ids,
        video_ranges,
        matrix,
    })
}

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
