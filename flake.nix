{
  description = "tube-scout – YouTube lecture video analytics CLI + admin web UI";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
    flake-utils.url = "github:numtide/flake-utils";
    agenix = {
      url = "github:ryantm/agenix";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    # rust-overlay pins a specific rustc/cargo toolchain from
    # rust-toolchain.toml so the spec 019 Rust worker workspace builds
    # against a known channel regardless of nixpkgs drift (research.md §5).
    rust-overlay = {
      url = "github:oxalica/rust-overlay";
      inputs.nixpkgs.follows = "nixpkgs";
    };
  };

  outputs = { self, nixpkgs, flake-utils, agenix, rust-overlay, ... }:
    let
      # NixOS module: services.tube-scout-admin-web.{enable,package,...}.
      # Consumers must `imports = [ inputs.tube-scout.nixosModules.default
      # inputs.agenix.nixosModules.default ];` and supply their own
      # `services.tube-scout-admin-web.package` derivation (uv2nix etc.).
      adminWebModule = import ./nix/module.nix;
    in
    {
      nixosModules = {
        default = adminWebModule;
        tube-scout-admin-web = adminWebModule;
      };
    } // flake-utils.lib.eachDefaultSystem (system:
      let
        # Apply rust-overlay so `pkgs.rust-bin.fromRustupToolchainFile`
        # is available for pinning the spec 019 Rust worker toolchain.
        pkgs = import nixpkgs {
          inherit system;
          overlays = [ (import rust-overlay) ];
        };

        # Separate instantiation that permits unfree packages (NVIDIA cuDNN
        # ships under the cuDNN EULA). Scoped to the optional `gpu` shell so
        # the default shell remains fully free-software. The rust-overlay
        # is also applied here so the GPU shell shares the same rustc
        # binary as default + rust shells (rust-overlay itself pulls no
        # unfree packages).
        pkgsUnfree = import nixpkgs {
          inherit system;
          config.allowUnfree = true;
          overlays = [ (import rust-overlay) ];
        };

        # Rust toolchain pinned via ./rust/rust-toolchain.toml (channel
        # 1.87 — introduced in spec 019 T002, bumped since; the toml is
        # the single source of truth). Reused by devShells.default,
        # devShells.gpu, and devShells.rust so cargo behaviour is
        # identical across shells.
        rustToolchain = pkgs.rust-bin.fromRustupToolchainFile
          ./rust/rust-toolchain.toml;

        # Note (pyproject extras ↔ devShell parity, audit v3 G-3.a 2026-05-17):
        # Whenever a new heavyweight runtime dependency lands in
        # pyproject.toml [project.optional-dependencies].asr / .pdf / .ml-*,
        # check if it dlopens a system library (CUDA, cairo, etc.). If so,
        # add the matching nixpkgs package to commonBuildInputs (CPU-safe)
        # or to devShells.gpu.buildInputs (GPU-only / unfree), and mirror
        # the path under shellHook LD_LIBRARY_PATH. See CLAUDE.md
        # "Consistency Invariants".
        commonBuildInputs = with pkgs; [
          # Python
          python311

          # WeasyPrint system dependencies
          pango
          cairo
          gdk-pixbuf
          glib
          harfbuzz
          fontconfig
          freetype

          # Build tools
          pkg-config

          # Chromaprint fingerprinting + ffmpeg audio decode
          # (spec 013 services/audio_fingerprint.py + audio_extract.py)
          chromaprint
          ffmpeg
          zlib
          stdenv.cc.cc.lib

          # sqlite CLI for ad-hoc inspection of content_reuse.db.
          # Also required for runtime: faster-whisper / worker_pool atomic
          # claim relies on SQLite >= 3.35 (RETURNING). audit v3 F-1 G-1.b.
          sqlite

          # openssl: build-time dep of the spec 019 rust workspace via
          # openblas-build -> ureq -> native-tls -> openssl-sys. With the
          # `openblas-system` feature the download path is dead at run
          # time, but openssl-sys still compiles. Lives in
          # commonBuildInputs (CLAUDE.md Consistency Invariants §1) so
          # `cargo build` of rust/ succeeds from default + gpu + rust
          # shells alike.
          openssl

          # agenix CLI for editing department/shared *.age files
          agenix.packages.${system}.default
        ];

        commonLibPath = pkgs.lib.makeLibraryPath (with pkgs; [
          pango
          cairo
          gdk-pixbuf
          glib
          harfbuzz
          fontconfig
          freetype
        ]);

        commonShellHookPrefix = ''
          export LD_LIBRARY_PATH_BASE="${commonLibPath}:${pkgs.chromaprint}/lib:${pkgs.zlib}/lib:${pkgs.stdenv.cc.cc.lib}/lib"
          export PKG_CONFIG_PATH="${pkgs.openssl.dev}/lib/pkgconfig:${pkgs.openblas}/lib/pkgconfig:''${PKG_CONFIG_PATH}"
        '';

        # CTranslate2 4.7.x GPU runtime dlopen requirements (audit v3 G-4,
        # 2026-05-17, binary analysis on nixpkgs rev 8110df5 / CUDA 12.9).
        # faster-whisper -> CTranslate2 -> dlopen the following at first
        # GPU model load. Each MUST resolve via LD_LIBRARY_PATH or the
        # process raises a generic RuntimeError that is hard to attribute
        # (asr.py F-3a now classifies these explicitly).
        #
        # dlopen targets (confirmed by binary analysis, cuRAND NOT used):
        #   - libcudnn.so.9          (cudaPackages.cudnn)
        #   - libcudnn_ops.so.9      (cudaPackages.cudnn)
        #   - libnvrtc.so.12         (cudaPackages.cuda_nvrtc)
        #   - libcublas.so.12        (cudaPackages.libcublas)
        #   - libcublasLt.so.12      (cudaPackages.libcublas)
        #   - libcudart.so.12        (cudaPackages.cuda_cudart)
        #   - libcuda.so.1           (kernel-provided, host driver)
        #
        # gpuLibPath centralizes the path list so additions stay in one
        # place. Adding/removing CUDA components requires updating both
        # buildInputs and gpuLibPath (CLAUDE.md Consistency Invariants).
        #
        # F-1 follow-up (2026-05-17): cudaPackages.{cudnn, cuda_nvrtc,
        # libcublas} are multi-output derivations whose default ``out``
        # contains only LICENSE + nix-support; the actual shared
        # libraries live in the ``.lib`` output. cuda_cudart keeps its
        # default ``out`` shape (lib/ + include/). Use ``.lib or .``
        # so we always pick the output that holds libcublas.so.12 etc.
        #
        # Invariant when adding a new CUDA derivation here (CLAUDE.md
        # Consistency Invariants §4):
        #   1. Always use the ``(p.lib or p)`` fallback — never bare
        #      ``cudaPackages.foo`` — even if today its default ``out``
        #      contains lib/. nixpkgs may split outputs in any release.
        #   2. After the edit, verify in a fresh ``nix develop .#gpu``
        #      shell that the .so actually resolves, e.g.
        #          ls $LD_LIBRARY_PATH | tr : '\n' | xargs -I{} \
        #              find {} -maxdepth 1 -name 'libcublas.so.12'
        #      ``tube-scout doctor`` (F-12 follow-up) catches the same
        #      class of regression in CI.
        gpuLibPath = with pkgsUnfree; [
          (cudaPackages.cudnn.lib or cudaPackages.cudnn)
          (cudaPackages.cuda_nvrtc.lib or cudaPackages.cuda_nvrtc)
          (cudaPackages.libcublas.lib or cudaPackages.libcublas)
          (cudaPackages.cuda_cudart.lib or cudaPackages.cuda_cudart)
        ];

        gpuLibPathString = pkgs.lib.concatMapStringsSep ":"
          (p: "${p}/lib") gpuLibPath;
      in
      {
        # Default shell: CPU-only. faster-whisper still works via the
        # CTranslate2 CPU backend (int8). No unfree dependencies.
        # spec 019: ships rustToolchain + openblas so `cargo build` of
        # the rust/ workspace (tube-scout-core uses
        # ndarray-linalg["openblas-system"]) succeeds from the default
        # shell. Closure grows ~20-50 MB but avoids a footgun where
        # cargo build silently links against a missing system lib.
        devShells.default = pkgs.mkShell {
          buildInputs = commonBuildInputs ++ [
            rustToolchain
            pkgs.openblas
          ];

          shellHook = ''
            ${commonShellHookPrefix}
            export LD_LIBRARY_PATH="$LD_LIBRARY_PATH_BASE:''${LD_LIBRARY_PATH}"
          '';
        };

        # GPU shell: adds CUDA cuDNN + NVRTC + cuBLAS + cudart for
        # faster-whisper GPU inference. cuDNN is distributed under NVIDIA's
        # cuDNN EULA (unfree); pkgsUnfree opts in to that license. Enter
        # explicitly:
        #   nix develop .#gpu
        # or in direnv:
        #   echo 'use flake .#gpu' > .envrc.local && direnv allow
        # spec 019: includes the same rustToolchain + openblas as the
        # default shell so GPU developers can also run `cargo build`.
        # gpuLibPath / gpuLibPathString remain untouched (CLAUDE.md
        # Consistency Invariants §1 + §3).
        devShells.gpu = pkgsUnfree.mkShell {
          buildInputs = commonBuildInputs ++ gpuLibPath ++ [
            rustToolchain
            pkgsUnfree.openblas
          ];

          shellHook = ''
            ${commonShellHookPrefix}
            export LD_LIBRARY_PATH="$LD_LIBRARY_PATH_BASE:${gpuLibPathString}:''${LD_LIBRARY_PATH}"
          '';
        };

        # Standalone Rust worker binary derivation (spec 019 T008).
        # Built with `nix build .#tube-scout-worker`. Used by Python
        # orchestrator via `subprocess.Popen([./bin/tube-scout-worker, ...])`.
        # MUST NOT pull CUDA into the closure (research.md §5) — the worker
        # is CPU-only and links system openblas via `openblas-system`
        # feature on ndarray-linalg.
        packages.tube-scout-worker = pkgs.rustPlatform.buildRustPackage {
          pname = "tube-scout-worker";
          version = "0.7.1";

          # Limit the source to ./rust so changes to Python sources do not
          # invalidate the Rust build cache. The workspace lockfile must be
          # checked in (`rust/Cargo.lock`) — see `cargoLock` below.
          src = ./rust;

          # `cargoLock.lockFile` is preferred over `cargoHash` when the
          # lockfile lives in-repo: it does not require a vendored-tarball
          # hash re-computation on every dependency bump. Network access
          # during fixed-output dependency fetch is controlled by Nix.
          cargoLock = {
            lockFile = ./rust/Cargo.lock;
          };

          # Build only the worker binary; the core crate is a lib pulled
          # in transitively.
          cargoBuildFlags = [ "--bin" "tube-scout-worker" ];

          # ndarray-linalg["openblas-system"] links against system openblas.
          # rusqlite uses bundled by default; we still expose system sqlite
          # for parity with devShells.rust and future `bundled-sqlite` =
          # off opt-ins.
          # openssl: transitive build-time dep via openblas-build → ureq
          # → native-tls. With `openblas-system` the download path is dead
          # at runtime but openssl-sys still compiles.
          nativeBuildInputs = [
            pkgs.pkg-config
          ];
          buildInputs = [
            pkgs.openblas
            pkgs.sqlite
            pkgs.chromaprint
            pkgs.openssl
          ];

          # `cargo test` runs in the buildRustPackage `checkPhase`; the
          # spec 019 contract tests need SQLite/chromaprint at runtime
          # which are already in buildInputs. Disable until T010+ wire up
          # the real test surface (current stub has no tests).
          doCheck = false;

          meta = with pkgs.lib; {
            description = "tube-scout content-reuse analysis worker (Rust)";
            license = licenses.mit;
            mainProgram = "tube-scout-worker";
            platforms = platforms.linux;
          };
        };

        # Rust-only shell: minimal closure for working inside ./rust
        # without pulling the full Python toolchain. Used by spec 019
        # CI lanes and contributors who only edit the Rust worker.
        # rusqlite links against system libsqlite3 (sqlite), fpcalc is
        # invoked as a subprocess by integration tests (chromaprint),
        # and ndarray-linalg["openblas-system"] needs openblas + pkg-config.
        devShells.rust = pkgs.mkShell {
          buildInputs = [
            rustToolchain
            pkgs.pkg-config
            pkgs.openblas
            pkgs.sqlite
            pkgs.chromaprint
            # openssl: transitive dep of openblas-build (via ureq/native-tls).
            # With `openblas-system` feature we link against the system
            # openblas, so the download path is dead — but cargo still
            # compiles openssl-sys at build time. spec 019 T008.
            pkgs.openssl
          ];

          shellHook = ''
            export PKG_CONFIG_PATH="${pkgs.openblas}/lib/pkgconfig:${pkgs.openssl.dev}/lib/pkgconfig:''${PKG_CONFIG_PATH}"
          '';
        };
      });
}
