//! Library facade for the `tube-scout-worker` binary.
//!
//! The orchestration entry point lives in `src/main.rs`; the modules below
//! expose the internal building blocks that integration tests (and the
//! binary itself, once T042 wires them in) can call directly.
//!
//! The current state is a deliberate TDD scaffold: every public item in
//! `pair_iter` and `tier1` is a stub introduced solely so that the RED
//! integration tests authored in T035 / T036 can name the surface that
//! T038 / T040 will fill in.

pub mod checkpoint;
pub mod pair_iter;
pub mod progress;
pub mod tier1;
pub mod tier2;
