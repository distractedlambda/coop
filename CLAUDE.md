# COOP

COOP ("Codegen Out Of Process") is a single `coop` executable, statically linking LLVM 23, that
compilers run as a subprocess for optimization, code generation, and target queries, speaking a
small binary protocol over stdin/stdout; plus a Rhombus client library.

**Read [`PLAN.md`](PLAN.md) at the start of every session**: it holds the design, the roadmap of
session-sized chunks, open questions (with the defaults to follow until answered), and a session
log. Update it at the end of a session (status, checklist, log entry with decisions and
measurements) and commit it with the work.

## Building

- Four CMake presets (`CMakePresets.json`), each paired with an LLVM install prefix:
  - `dev`: any installed LLVM 23 found the usual way (e.g., a distribution's `libLLVM`), no
    sanitizers. For quick iteration.
  - `test`: `.llvm/test`, built by `scripts/build-llvm.sh --config test` (UBSan with its runtime,
    LLVM assertions on).
  - `release`: `.llvm/release`, built by `scripts/build-llvm.sh --config release` (ThinLTO,
    `-O2`, no assertions or sanitizers, split debug info). On Linux it is a fully static musl
    executable with mimalloc, built with the host's clang/lld against a sysroot from
    `scripts/make-musl-sysroot.sh` (`.llvm/musl-sysroot`, made on demand).
  - `hardened`: `.llvm/hardened` (`--config hardened`), `release` plus LLVM assertions and
    trapping UBSan; the executable is `coop-hardened`. Releases ship both.
  - `build-llvm.sh --libc glibc` makes glibc variants of the last two, for comparisons.
- `cmake --preset <name> && cmake --build --preset <name>`; output lands in `build/<name>/`.
- Building an LLVM prefix takes 6–10 minutes on 8 cores; run it in the background. Pinned versions
  of LLVM, mimalloc, and the Alpine sysroot live in `scripts/versions.sh`.
- Everything under `.llvm/` (downloads, sources, build trees, prefixes, sysroot) is generated and
  ignored by git. The prefixes can live elsewhere: pass `--prefix` to the script and
  `-DCOOP_LLVM_PREFIX=...` to CMake.
- `cmake/ubsan-ignorelist.txt` applies to LLVM and coop alike; every coop-specific entry must say
  why it exists.

## CI

- `.github/workflows/ci.yml` stays thin; its steps live in `scripts/ci/` (and `build-llvm.sh`) so
  they also run outside of GitHub Actions, e.g., in an `ubuntu:24.04` container to rehearse a
  Linux job. LLVM prefixes are cached under keys from `scripts/ci/llvm-cache.sh`; changing any
  file it hashes rebuilds all nine prefixes in CI (30–90 minutes each). Passing coop builds are
  cached too (`scripts/ci/coop-cache.sh`), so changes that touch only the Rhombus library don't
  rebuild coop; the `rhombus` jobs test the library against those cached builds.
- Check workflows with `actionlint` and scripts with `shellcheck` before committing.
- Nobody but the user can push, so CI results come back from them; make each round trip count.
- A tag `v<version>` makes a draft GitHub release (`v<version>-<suffix>` a draft prerelease,
  which the package catalog ignores); [`RELEASING.md`](RELEASING.md) describes releases,
  versions (coop's is in `CMakeLists.txt` and is also the Rhombus packages'; it must be a valid
  Racket version; `scripts/set-version.sh` changes it everywhere, and
  `scripts/ci/check-version.sh` checks that all agree), and the package catalog.
- `coop -licenses` prints the license texts in `licenses/`, which CMake embeds; update them (see
  `licenses/README.md`) when the pinned versions in `scripts/versions.sh` change.

## Protocol and tests

- [`docs/protocol.md`](docs/protocol.md) is the authoritative protocol spec; change it together
  with any change to the wire format, and keep `tests/coop_client.py` (an independent client
  written from the spec, not from the C++) in step with it.
- Tests: `ctest --test-dir build/<preset> --output-on-failure` runs the end-to-end suite in
  `tests/` (Python 3.10+, standard library only) against that preset's `coop`; or run
  `COOP=<path> python3 -m unittest discover -s tests` directly. Run it against `test` (UBSan,
  assertions) before committing, and against `release`/`hardened` when touching the build.
- `scripts/bench.py` benchmarks a build through the protocol (timing `Compile` requests); run it
  under `hyperfine` to compare builds.

## Rhombus library

- `rhombus/coop-lib` (collection `coop`) is the client library and `rhombus/coop` holds its tests
  and Scribble docs, which are its reference; `rhombus/coop-hardened` only depends on the
  hardened executables' packages. `coop-lib` depends on a package per platform holding the `coop`
  executable (`coop-<platform>`), which `scripts/racket-binary-package.sh` makes. For
  development, install local builds as those packages first (`scripts/link-dev-coop.sh
  build/release/coop build/hardened/coop-hardened`), then the library as linked packages
  (`raco pkg install --auto --link rhombus/coop-lib rhombus/coop`), and rebuild after edits
  with `raco setup --pkgs coop coop-lib`.
- Tests: `scripts/ci/test-rhombus.sh build/<preset>/coop` (or `COOP=<absolute path> raco test
  rhombus/coop/coop/tests`; `raco test` changes directories). Run them along with the Python suite when touching the protocol;
  a protocol change means changing the library, its docs, `docs/protocol.md`, and
  `tests/coop_client.py` together.
- Rhombus code follows the user's Rhombus style, and the docs their Scribble prose style (see
  their global instructions).

## C++ conventions

- C++20, LLVM's naming and coding conventions, 100-column lines.
- No RTTI and no exceptions (to match LLVM); use `llvm::Error`/`llvm::Expected`.
- Use LLVM's C++ APIs; use the C API only for functionality that exists only there.
- coop is single-threaded and stateless across requests: no per-process state a client could
  observe, beyond LLVM's global `cl::opt`s set from coop's own command line.
