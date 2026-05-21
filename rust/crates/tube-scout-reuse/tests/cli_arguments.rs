//! Contract tests for the `tube-scout-worker` binary CLI surface.
//!
//! These tests pin two boundary contracts from `worker-protocol.md`:
//!   - §10: `--version` must emit `tube-scout-worker <semver> (sqlite-schema v5)`
//!     so the Python orchestrator can verify schema/binary alignment before
//!     spawning a long-running analysis.
//!   - §2: invocation missing any required argument (here, `--db`) must exit
//!     with status code `2`, mirroring `clap`'s standard usage-error code.
//!
//! The binary path is resolved via `CARGO_BIN_EXE_tube-scout-worker`, which
//! Cargo populates for integration tests at compile time, so no extra dev
//! dependency (e.g. `assert_cmd`) is required.

use std::process::Command;

/// `--version` output must include the SQLite schema marker.
///
/// Anchored to `worker-protocol.md §10`. The current T006 stub prints only
/// `tube-scout-worker <version>` and therefore must fail this assertion until
/// T031 wires up clap-based version formatting.
#[test]
fn test_version_output_includes_sqlite_schema_v5_suffix() {
    let bin = env!("CARGO_BIN_EXE_tube-scout-worker");
    let output = Command::new(bin)
        .arg("--version")
        .output()
        .expect("worker binary should be runnable");

    let stdout = String::from_utf8_lossy(&output.stdout);

    assert!(
        stdout.contains("tube-scout-worker"),
        "expected stdout to contain binary name; got: {stdout:?}"
    );
    assert!(
        stdout.contains("(sqlite-schema v5)"),
        "expected stdout to contain '(sqlite-schema v5)' suffix per worker-protocol.md §10; got: {stdout:?}"
    );
}

/// Missing the required `--db` argument must terminate the process with
/// exit code `2`.
///
/// Anchored to `worker-protocol.md §2`. The current T006 stub does not parse
/// arguments at all and exits `0`, so this assertion is expected to fail until
/// T031 introduces clap-driven argument validation.
#[test]
fn test_missing_db_arg_exits_with_code_2() {
    let bin = env!("CARGO_BIN_EXE_tube-scout-worker");
    let output = Command::new(bin)
        .args([
            "--run-id",
            "test-run-id",
            "--department",
            "nursing",
            "--mode",
            "full",
        ])
        // intentionally omitting --db to trigger the usage error
        .output()
        .expect("worker binary should be runnable");

    assert_eq!(
        output.status.code(),
        Some(2),
        "expected exit code 2 when --db is missing; got status: {:?}, stderr: {:?}",
        output.status,
        String::from_utf8_lossy(&output.stderr)
    );
}
