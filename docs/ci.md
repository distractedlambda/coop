# CI

One workflow, `.github/workflows/ci.yml`, on pushes to `main`, tags `v*`, pull requests, by hand,
and weekly. It stays thin: the steps live in `scripts/ci/` (and `scripts/build-llvm.sh`), so they
also run outside of GitHub Actions, e.g., in an `ubuntu:24.04` container to rehearse a Linux job.
Check the workflow with `actionlint` and the scripts with `shellcheck` (`.shellcheckrc` lets it
follow `versions.sh`). Only the user can push, so results come back from them; make each round
trip count. The repository is assumed to be public (free `ubuntu-24.04-arm` runners and larger
free Linux runners need that).

## Runners and toolchains

- `ubuntu-24.04` (x86_64), which also cross-compiles for macOS; `ubuntu-24.04-arm` (aarch64);
  and `macos-15` (aarch64), only for the `macos` job, which tests the macOS executables. GitHub's
  macOS runners are too often unavailable to build on (and the LLVM prefixes took 51–75 minutes
  there), so nothing else waits for that job.
- `scripts/ci/install-toolchain.sh`: on Linux, clang, lld, and LLVM's binutils from apt.llvm.org
  in major version `CI_CLANG_MAJOR` (in `versions.sh`), with compiler-rt's UBSan runtime, first
  on `PATH`, after checking that the tools the builds use are there, including those that
  `cmake/macos-toolchain.cmake` names (`ld64.lld`, `llvm-libtool-darwin`, `dsymutil`, ...).
  Cross builds for macOS also use the SDK that `scripts/make-macos-sdk.sh` makes (see
  [`building.md`](building.md#cross-compiling-for-macos)). On macOS, the script only installs
  Ninja, for native builds; the `macos` job doesn't run it.

## Jobs

All but the `macos` job run on Linux. The platforms are `x86_64-linux`, `aarch64-linux`, and
`aarch64-macos` (cross-compiled on `ubuntu-24.04`); the first two jobs run once per (platform,
config), so 8 times each: `test`, `release`, and `hardened` for Linux, and `release` and
`hardened` for macOS. CI doesn't build `dev`, nor `test` for macOS, which would need UBSan's
runtime, which the SDK lacks.

- `llvm` looks up its prefix in the cache, and only on a miss installs the toolchain, builds the
  prefix, and saves it.
- `coop` waits for all the `llvm` jobs but runs unless the run was cancelled. It looks up its
  build in the coop cache; on a miss (and in every scheduled run, so that runner changes don't go
  unnoticed for long) it restores the prefix, builds with the preset (`<config>-macos` for
  macOS), runs the Python suite with `ctest` (for Linux; the `macos` job runs it for macOS), and,
  for `release` and `hardened`, runs `scripts/ci/check-executable.sh` and
  `scripts/ci/package.sh`. The checks and the tests both run whenever the build succeeded, so one
  failure doesn't hide the other's results; packaging and saving to the cache need them all to
  pass. On a hit it restores the cached build. Either way it uploads the packages.
  - `check-executable.sh` checks by the executable's platform (`scripts/exe-platform.sh`). For
    Linux: no `PT_INTERP` or `PT_DYNAMIC`, a `.gnu_debuglink`, and coop's own DWARF in
    `<exe>.debug`. For macOS: only `/usr/lib` and `/System/Library` libraries, a valid ad-hoc
    code signature after `strip`, and a `<exe>.dSYM` with the executable's UUID and coop's own
    DWARF. It checks the signature with `codesign` on macOS, and elsewhere with
    `scripts/ci/check-macho-signature.py`, which recomputes its page hashes.
- `rhombus` (Linux only, so 6 jobs) restores the `coop` job's build from the cache and runs the
  Rhombus suite with `test-rhombus.sh`, after `install-racket.sh` installs the official Rhombus
  1.1 release's "Rhombus + Racket minimal" distribution (Racket 9.3, prebuilt `rhombus-lib`, no
  docs; on macOS, copied out of the `.dmg` with `hdiutil` and `ditto`). It is pinned with
  SHA-256s in `install-racket.sh` rather than `versions.sh`, whose hash is in every LLVM cache
  key. If a `coop` job failed, its `rhombus` job fails too. Nothing builds the Rhombus docs,
  which would need the full distribution.
- `packages` (one per platform) restores the `release` and `hardened` builds and makes the
  Racket packages (`scripts/ci/racket-packages.sh`, which names them after the executables'
  platform, so macOS's are made on Linux too). For Linux, it then installs them into the pinned
  Rhombus from a local catalog, checks that `coop.Process` finds the bundled executables
  (`scripts/ci/check-bundled.rhm`), and runs the library's tests against them
  (`scripts/ci/test-racket-packages.sh`). It uploads the executables' packages from every
  platform and the source packages from x86_64 Linux.
- `macos`, the only job on `macos-15`, downloads the macOS archives and packages that the
  `coop` and `packages` jobs uploaded, and runs everything that needs macOS:
  `check-executable.sh` (with `codesign`), the Python suite against both executables, the
  packages' tests, and the Rhombus suite against both executables (with the library that the
  packages' tests installed). Each step runs whenever what it needs is there. It is one job
  rather than several so that a run needs only one macOS runner. No other job needs it, so when
  no runner turns up, the rest of the run, `release` included, goes ahead without it.
- `release` (only for tags) needs `coop`, `rhombus`, and `packages`, but not `macos`, and makes
  a draft GitHub release (`scripts/ci/release.sh`); see [`releasing.md`](releasing.md).

So a change to the Rhombus library alone runs only quick `llvm` and `coop` jobs (lookups, cache
restores, uploads) before the `rhombus`, `packages`, and `macos` jobs.

Concurrency: a newer run of a pull request cancels the older one, `macos` job and all. Other runs
neither wait for nor cancel each other (their concurrency group is the run's own ID): cancelling
a run on `main` would throw away LLVM builds about to be cached, and waiting for it would hold up
every later run behind a `macos` job that is still waiting for a runner. The price is that two
runs on `main` close together may build the same LLVM prefixes at once; the second to finish
can't save its entry, which `actions/cache/save` only warns about.

## Archives

`package.sh` makes `<exe>-<arch>-<os>.tar.xz` (just the executable) and
`<exe>-<arch>-<os>-debug.tar.xz` (just `<exe>.debug` or `<exe>.dSYM`, so extracting both into
one directory puts the debug info where debuggers look), with `<arch>-<os>` the executable's
platform (`exe-platform.sh`): `<arch>` `x86_64` or `aarch64` (also for macOS) and `<os>` `linux`
or `macos`. Each is uploaded unzipped (`actions/upload-artifact` with `archive: false`) as an
artifact of its own; 12 per run. The `macos` job downloads macOS's and unpacks them where the
`<config>-macos` presets build.

## Caches

- LLVM prefixes (`scripts/ci/llvm-cache.sh`, which the `llvm` and `coop` jobs both call so that
  they agree on keys and paths; `--os macos` for the cross builds): `actions/cache/restore` and
  `actions/cache/save`, split so that a built prefix is saved even if later steps fail. The key
  is `llvm-<epoch>-<config>-<os>-<arch>-<toolchain>-<hash>` (`macos-arm64` for the cross
  builds), where the hash covers `build-llvm.sh`, `fetch.sh`, `make-musl-sysroot.sh`,
  `make-macos-sdk.sh`, `versions.sh`, both toolchain files, and the UBSan ignore list, so
  changing any of them rebuilds all eight prefixes (22–48 minutes each on the Linux runners).
  The toolchain is clang's major version (patch releases read each other's bitcode, and
  apt.llvm.org replaces them), taken from `CI_CLANG_MAJOR` so that jobs compute keys without
  installing clang; for native builds on macOS, which CI doesn't make, it is Apple's full clang
  build number. Musl prefixes are cached with the sysroot they were built against, whose Alpine
  packages aren't pinned, and macOS prefixes with the SDK, whose libc++ coop links.
- The `llvm` jobs only check that an entry exists (`lookup-only`), except in the weekly run,
  which downloads every entry so that none goes 7 days without an access (GitHub's eviction
  rule). The eight entries take ~4–5 GB of the 10 GB per-repository budget (289–698 MB each
  for Linux; for macOS, ~364 MB for `release` and ~643 MB for `hardened`, measured locally as
  zstd-compressed tars). If eviction or size still bites, store prefixes as release
  assets or OCI artifacts on GHCR instead.
- coop builds (`scripts/ci/coop-cache.sh`): the key is
  `coop-<epoch>-<the LLVM key without its prefix>-<hash>`, where the hash covers everything that
  goes into coop or decides whether it passes (`src/`, the CMake files, `tests/`, the scripts
  that check and package it, and the workflow), but not the Rhombus library. An entry holds the
  executable plus, for `release` and `hardened`, the two archives, so a run that reuses a build
  can still upload them. That is ~1.2 GB per change to coop across the three platforms. Stale
  entries are never accessed again, and a job that saves an entry has restored its LLVM prefix
  first, so least-recently-used eviction should drop stale coop builds before prefixes.
- The `macos` job uses no cache: it gets the builds as the run's artifacts, which don't depend
  on how a Linux runner would compress a cache entry.
