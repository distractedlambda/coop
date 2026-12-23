# COOP

COOP ("Codegen Out Of Process") is a single `coop` executable, statically linking LLVM 23, that
compilers run as a subprocess for optimization, code generation, and target queries, speaking a
small binary protocol over stdin/stdout; plus a Rhombus client library.

## Docs

Read the ones the task touches, not all of them:

- [`docs/protocol.md`](docs/protocol.md): the protocol, authoritative, including which checks
  coop makes and which fatal errors it leaves to LLVM.
- [`docs/design.md`](docs/design.md): how `coop` works inside, the policy for what it checks, and
  a map of `src/`.
- [`docs/building.md`](docs/building.md): the build configurations, LLVM's settings, static musl,
  and benchmark numbers.
- [`docs/testing.md`](docs/testing.md): the test suites; [`fuzz/README.md`](fuzz/README.md): the
  fuzzer.
- [`docs/ci.md`](docs/ci.md): the jobs and caches; [`docs/releasing.md`](docs/releasing.md):
  versions, packages, and making a release.
- [`docs/backlog.md`](docs/backlog.md): what's next and ideas for later. Take work from it when
  the user doesn't say what to do.
- `rhombus/coop/coop/scribblings/coop.scrbl`: the Rhombus library's reference.

Keep the docs current with the work, in the same commit: they describe what exists, with the
reasons and measurements behind decisions. No session logs or history.

## Building

- Presets `dev` (any installed LLVM 23, for quick iteration), `test` (UBSan, assertions),
  `release`, and `hardened` (`coop-hardened`); `cmake --preset <name> && cmake --build --preset
  <name>`, with output in `build/<name>/`. All but `dev` need an LLVM prefix in `.llvm/<name>`
  from `scripts/build-llvm.sh --config <name>`, which takes 6–10 minutes on 8 cores; run it in
  the background. Everything under `.llvm/` is generated and ignored by git.
- `release-macos` and `hardened-macos` cross-compile for AArch64 macOS on Linux, against
  `.llvm/<config>-macos` from `build-llvm.sh --config <config> --os macos` (see
  `docs/building.md`). Their executables can't run here; CI's `macos` job tests them.
- Every coop-specific entry in `cmake/ubsan-ignorelist.txt` must say why it exists.
- When the pinned versions in `scripts/versions.sh` change, update `licenses/` (see
  `licenses/README.md`).
- coop's version (in `CMakeLists.txt`, also the Rhombus packages') changes only with
  `scripts/set-version.sh`; see `docs/releasing.md`.

## CI

- Check the workflow with `actionlint` and scripts with `shellcheck` before committing.
- Changing any file that `scripts/ci/llvm-cache.sh` hashes rebuilds all nine LLVM prefixes in CI
  (30–90 minutes each).
- Nobody but the user can push, so CI results come back from them; make each round trip count.

## Protocol and tests

- A protocol change means changing `docs/protocol.md`, `tests/coop_client.py` (an independent
  client written from the spec, not from the C++), the Rhombus library, and its docs together.
- `ctest --test-dir build/<preset> --output-on-failure` runs the Python suite (or `COOP=<path>
  python3 -m unittest discover -s tests`). Run it against `test` before committing, and against
  `release` and `hardened` when touching the build.
- `scripts/ci/test-rhombus.sh build/<preset>/coop` runs the Rhombus suite; run it too when
  touching the protocol or the library.

## Rhombus library

- `rhombus/coop-lib` (collection `coop`; `#lang rhombus/static`, with `private/wire.rhm`,
  `types.rhm`, and `process.rhm`) is the library, and `rhombus/coop` holds its tests (dynamic
  Rhombus) and Scribble docs; `rhombus/coop-hardened` only depends on the hardened executables'
  packages.
- For development, install local builds as the executables' packages first
  (`scripts/link-dev-coop.sh build/release/coop build/hardened/coop-hardened`), then the library
  as linked packages (`raco pkg install --auto --link rhombus/coop-lib rhombus/coop`), and
  rebuild after edits with `raco setup --pkgs coop coop-lib`.
- Rhombus code follows the user's Rhombus style, and the docs' sources their Scribble formatting
  conventions (see their global instructions).

## C++ conventions

- C++20, LLVM's naming and coding conventions, 100-column lines.
- No RTTI and no exceptions (to match LLVM); use `llvm::Error`/`llvm::Expected`.
- Use LLVM's C++ APIs; use the C API only for functionality that exists only there.
- coop is single-threaded and stateless across requests: no per-process state a client could
  observe, beyond LLVM's global `cl::opt`s set from coop's own command line.
