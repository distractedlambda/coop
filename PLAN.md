# COOP plan

This is the working plan for COOP ("Codegen Out Of Process"). It is meant to be read at the start
of every working session and updated at the end of it.

**How to use this file**
- Start a session by reading this whole file, then pick the first open item in the
  [roadmap](#roadmap) (unless the user asks for something else); the backlog there holds ideas
  for later sessions.
- When a session finishes, mark its status, tick its checklist, record decisions and measurements
  in the [session log](#session-log), and revise later sessions if what was learned changes them.
  Commit the updated plan along with the work.
- Sections marked **(draft)** are proposals; the session that implements them makes the final call
  and moves the authoritative version elsewhere (e.g., `docs/protocol.md`), leaving a pointer here.
- Questions for the user live in [open questions](#open-questions); each has a default that
  sessions follow until the user answers.

## Goals

- One executable, `coop`, statically linking LLVM 23, that a compiler runs as a long-lived
  subprocess for codegen. It reads requests from stdin and writes exactly one response per
  request to stdout, for as many requests as the client sends, and exits on EOF.
- A simple bespoke binary protocol (no protobuf, no JSON).
- Single-threaded, no pipelining: the client sends a request and waits for its full response.
  Parallelism comes from running several `coop` processes.
- Stateless: no handles or other per-process state that the client must track. Every request is
  self-contained.
- C++, using LLVM's C++ APIs directly (the C API only for functionality that exists only there).
  LLVM 23 only.
- Initial functionality:
  1. run an optimization pipeline over a module;
  2. compile a module (to an object file or assembly);
  3. query the available targets and information about particular targets (e.g., data layouts).
- Modules travel as bitcode. A request may carry several modules that act as one: the first is
  the *primary* module, and the rest are linked into it before the request is carried out.
- Tests run against builds with full UBSan in both LLVM and `coop`, with LLVM assertions on.
- GitHub CI for x86_64 Linux, aarch64 Linux, and aarch64 macOS that builds two release binaries
  statically linked with LLVM, both with ThinLTO, `-O2`, and split debug info: `coop` (no
  checks, for speed) and `coop-hardened` (LLVM assertions and UBSan in trap-only mode, in LLVM
  and coop alike), and that runs the test suite. LLVM builds are cached. (This replaced the
  original plan of one binary with full LTO, assertions, trapping UBSan, and `-Os`, which was
  ~3.5× slower than an ordinary optimized LLVM; see [Builds](#builds).)
- A Rhombus library in this repo that manages `coop` processes and offers one blocking method per
  request kind, returning decoded responses.

### Non-goals (for now)

- JIT compilation, linking object files into executables (lld), or anything else beyond the three
  functions above.
- Windows and x86_64 macOS hosts.
- Compatibility across protocol versions: the client library and `coop` ship together from this
  repo, and the client checks the protocol version once at startup (see the `Info` request).
- Defending against a hostile client. The decoder must be robust (bounds-checked, no UB on bad
  input), but `coop` trusts its client the way a compiler trusts its own input.

## Repository layout

```
LICENSE, README.md, PLAN.md, CLAUDE.md, RELEASING.md
licenses/                           third-party license texts that `coop -licenses` prints
CMakeLists.txt, CMakePresets.json   coop build; presets dev / test / release / hardened
cmake/musl-toolchain.cmake          toolchain for fully static musl builds (LLVM and coop)
cmake/release-toolchain.cmake       the release preset's toolchain (musl on Linux, else host)
cmake/ubsan-ignorelist.txt          UBSan ignore list for LLVM and coop alike
src/                                coop's C++ sources
docs/protocol.md                    authoritative wire-format spec
tests/                              end-to-end tests (Python, stdlib only) and .ll inputs
fuzz/                               coop-fuzz, a libFuzzer target, and its seed-corpus script
scripts/build-llvm.sh               builds an LLVM install prefix (+ mimalloc for musl) per config
scripts/make-musl-sysroot.sh        assembles the Alpine sysroot of musl builds
scripts/versions.sh                 pinned LLVM, mimalloc, and Alpine versions and SHA-256s, and CI's clang
scripts/racket-binary-package.sh    makes the Racket package of a coop executable
scripts/link-dev-coop.sh            installs local builds as those packages, for development
scripts/ci/                         CI steps that also run outside of GitHub Actions
.github/workflows/ci.yml            CI
rhombus/coop-lib/                   Rhombus client library (Racket package, collection `coop`)
rhombus/coop/                       umbrella package: Rhombus tests and Scribble docs
rhombus/coop-hardened/              depends on the hardened executables' packages
.llvm/ (git-ignored)                downloads, sources, build trees, prefixes, sysroot
```

## Architecture of `coop`

### Process setup

- `main` uses `llvm::InitLLVM`, initializes all targets (`InitializeAllTargetInfos`,
  `...TargetMCs`, `...AsmPrinters`, `...AsmParsers` for inline asm), and forwards its own
  command-line arguments to `llvm::cl::ParseCommandLineOptions`. That gives clients a stateless way
  to set LLVM's global `cl::opt`s for a whole process (e.g., `-x86-asm-syntax=intel`) without any
  per-request global state. Some LLVM code writes to `cl::opt`s itself (e.g., the SPIR-V
  subtarget changes `-spirv-ext` per vendor), so `main` records the command-line values of those
  options and `respond` resets them to those values before each request (`src/options.cpp`).
- **stdout protection**: LLVM occasionally prints to `llvm::outs()`/stdout. At startup, `dup` fd 1
  to a private descriptor used only for responses, then `dup2` stderr onto fd 1, so stray output
  lands on stderr instead of corrupting the protocol stream.
- stdin/stdout are read and written with plain `read`/`write` loops on the raw descriptors (no
  iostreams), with full-buffer reads and writes.
- EOF on stdin at a frame boundary → exit 0. EOF mid-frame → exit nonzero with a message on stderr.
- Errors that LLVM reports as fatal (`report_fatal_error`, assertion failures, UBSan traps) are not
  recoverable: the process dies, with whatever LLVM printed on stderr. The client detects this as
  EOF/exit and reports a crash (the Rhombus library can restart the process). A custom fatal-error
  handler only makes sure a recognizable message reaches stderr before exiting.

### Per-request processing

- Each request gets a fresh `LLVMContext` (dropped at the end of the request), so nothing leaks
  between requests and memory is returned.
- A context diagnostic handler collects warnings/remarks/notes into the response, and turns
  `DS_Error` diagnostics (e.g., inline-asm errors during codegen) into an error response instead of
  LLVM's default `exit(1)`.
- **Module loading**: each module is parsed with `llvm::parseIR`, which accepts bitcode and also
  textual IR (detected by magic). Bitcode is the protocol's format; textual IR is accepted as a
  convenience for tests and debugging.
- **Linking**: modules 2..n are linked into module 1 with `llvm::Linker::linkModules`, in order. A
  per-request flag selects `Linker::LinkOnlyNeeded` (treat the secondary modules like libraries).
  (Loading, linking, and reconciliation are in `src/modules.cpp`, as specified under "Modules"
  in `docs/protocol.md`.)
- **Target resolution** (shared by the target, optimize, and compile requests; `src/target.cpp`,
  specified under "Target specs" in `docs/protocol.md`): a *target spec* of
  triple, CPU, and feature string. The triple defaults to the primary module's triple (or the
  default target triple for `DescribeTarget`); CPU `"native"` means the host CPU and host
  features, for the host's architecture only. CPUs and features are checked against the target's
  tables before LLVM sees them (LLVM would only print a warning and ignore them). From the spec,
  build a `TargetMachine`. If the module has no data layout, set the target's; if it has a
  different one (compared as `DataLayout`s, not strings), that's an error. If the target's triple
  differs from the module's non-empty triple (both normalized), that's an error too.
- The verifier runs on each input module before linking (so errors name the module) and on the
  output of the pipeline (cheap relative to optimization; avoids confusing crashes deep inside
  passes).
- **What coop checks itself** (the user's decision, 2026-12-03): only what a release build of
  LLVM would get wrong quietly (e.g., ignore, or compile something other than what was asked
  for) or with undefined behavior (e.g., a segfault, or an assertion that only builds with
  assertions check). What LLVM reliably reports as a fatal error stays LLVM's responsibility,
  even though it crashes the process; `docs/protocol.md` lists the known ones ("Fatal errors
  that coop leaves to LLVM"), and `coop-fuzz` keeps them from LLVM so it can find new things
  (`fuzz/known-fatal-errors.cpp`). Every finding stays written down either way (in
  `docs/protocol.md`). The relocation- and code-model checks follow it too (the user's
  decision, 2026-12-04). One exception remains: the object-format rule for triples also rejects
  ~880 combinations that are fatal errors, because telling them apart from the ~2,000 that crash
  or compile quietly would take a much more complicated rule.

### Source structure

- `wire.{h,cpp}`: frame I/O and a bounds-checked reader/writer for the primitive encodings. The
  reader's failures are sticky (reads after one return zeros), so a handler decodes a whole
  request and checks once.
- `protocol.{h,cpp}`: protocol constants (kinds, error codes, severities, exit statuses),
  `RequestError` (an `llvm::ErrorInfo` with an error code), and the handler interface
  (`RequestContext`: the request's reader, a writer for the result, the diagnostics list).
- `server.{h,cpp}`: the request loop, dispatch by kind, response assembly (`respond`, which the
  fuzzer calls too), and the hidden `-coop-test-hook` that misbehaves on purpose for the tests.
- `options.{h,cpp}`: the `cl::opt`s that LLVM changes while working, recorded from the
  command line and restored before each request.
- `fuzzing.h`: what a `COOP_FUZZING` build (only `coop-fuzz`) substitutes for LLVM's
@@nothing@@
- `modules.{h,cpp}`: decoding `modules`, loading, linking, verification, triple/data-layout
  reconciliation; and writing a module in a response's format (bitcode or textual IR).
- `optimize.{h,cpp}`: decoding `optimize_options`, internalizing, and running a pipeline, shared by
  `Optimize` and `Compile`.
- `target.{h,cpp}`: target-spec decoding and resolution, and `TargetMachine`
  construction, including the module-flag defaults and the checks of relocation and code models
  that keep LLVM from quietly compiling ones a target lacks; and the check of thread-local
  variables before code generation.
- `diagnostics.{h,cpp}`: the context diagnostic handler, which appends to the response's
  diagnostics (respecting LLVM's remark filters) and keeps error diagnostics from exiting.
- `handlers/{info,targets,optimize,compile}.cpp`: one file per request kind.
- `main.cpp`: process setup (stdout protection, SIGPIPE, fatal-error handler, target
  initialization, `cl::opt` parsing).
- LLVM builds with `-fno-rtti` and `coop` must match; use `llvm::Error`/`Expected` instead of
  exceptions (`-fno-exceptions`).

## Protocol

**[`docs/protocol.md`](docs/protocol.md) is the authoritative spec** for the transport, exit
statuses, encoding, framing, responses, diagnostics, error codes, versioning, and every request
kind.

## Builds

There are four build configurations (plus `fuzz`, which is `test` with the fuzzer; see
[Testing](#testing)), each a CMake preset paired with an LLVM install prefix built by
`scripts/build-llvm.sh --config <name>` (default prefix `.llvm/<name>`; the presets look there,
and `-DCOOP_LLVM_PREFIX=` points them elsewhere). The script downloads the pinned LLVM source
tarball (`llvm-project-<ver>.src.tar.xz` from the GitHub release; SHA-256 checked), configures,
builds, and installs libraries, headers, and CMake exports only. CI and local development use the
same script. `--libc glibc` makes glibc variants of `release` and `hardened` (prefix
`.llvm/<name>-glibc`), for comparisons; no preset uses them.

Pinned versions live in `scripts/versions.sh`: LLVM **23.1.6**, mimalloc 3.7.1, Alpine 3.24.4. Any
LLVM 23.1.x works for `dev`.

| | `dev` | `test` | `release` | `hardened` |
|---|---|---|---|---|
| Executable | `coop` | `coop` | `coop` | `coop-hardened` |
| LLVM | any installed LLVM 23 (e.g., a distro's shared `libLLVM`) | built by script | built by script | built by script |
| LLVM assertions | whatever it has | on | off | on |
| UBSan | off | full, `-fno-sanitize-recover=all`, LLVM + coop | off | `-fsanitize-trap=undefined`, LLVM + coop |
| Optimization | `-O2 -g` coop | `-O2`, line tables for LLVM, `-g` coop | `-O2`, line tables for LLVM, `-g` coop | same as `release` |
| LTO | no | no | ThinLTO of LLVM + coop | ThinLTO of LLVM + coop |
| Linking | dynamic is fine | static LLVM | static LLVM; on Linux, fully static against musl | same as `release` |
| libc (Linux) | host's | glibc | musl, with mimalloc as the allocator | same as `release` |
| Debug info | inline | inline | split into a separate file | split into a separate file |

Notes:

- LLVM settings common to the scripted configs: `LLVM_TARGETS_TO_BUILD=all` (see open questions),
  `LLVM_ENABLE_PROJECTS=` (just LLVM), `LLVM_INCLUDE_TOOLS=OFF` (`LLVM_BUILD_TOOLS=OFF` alone
  still builds libLTO, libRemarks, and fuzzers, three of which link all of LLVM; with LTO that
  more than doubled the build time), `LLVM_BUILD_UTILS=OFF`, `LLVM_INCLUDE_{TESTS,EXAMPLES,
  BENCHMARKS,DOCS}=OFF`, `LLVM_OPTIMIZED_TABLEGEN=ON` (tablegen built separately, with the plain
  host compiler, unsanitized and optimized: much faster), and
  `LLVM_ENABLE_{ZLIB,ZSTD,LIBXML2,LIBEDIT,LIBPFM,CURL,HTTPLIB,FFI}=OFF` so the result has no
  surprise dependencies. On Linux, `LLVM_DEFAULT_TARGET_TRIPLE` is `<arch>-unknown-linux-gnu`
  (for musl builds, too), and LLVM links with lld.
- One UBSan ignore list, `cmake/ubsan-ignorelist.txt` (LLVM's own entries plus a section for
  coop's), goes to both LLVM and coop in every sanitized build.
- `test` uses LLVM's `LLVM_USE_SANITIZER=Undefined`, with `LLVM_UBSAN_FLAGS` set to
  `-fsanitize=undefined -fno-sanitize=vptr,function -fno-sanitize-recover=all` plus the ignore
  list. `vptr` can't work without RTTI anyway; `coop` uses exactly the same flags
  (`COOP_SANITIZE=undefined`) so the two halves agree. "Full UBSan" therefore means everything in
  `-fsanitize=undefined` except those two.
- `hardened` passes its sanitizer flags through `CMAKE_{C,CXX}_FLAGS` instead
  (`-fsanitize=undefined -fsanitize-trap=undefined`, same exclusions and ignore list;
  `COOP_SANITIZE=undefined-trap` for coop). `release` and `hardened` use `LLVM_ENABLE_LTO=Thin`
  so the installed static archives contain bitcode, and coop links with `COOP_LTO=thin` (CMake
  also supports `full`, which needs an LLVM prefix built with `LLVM_ENABLE_LTO=Full` and a
  ~20 GB link; see risk 1). On Linux this needs `clang`, `lld`, `llvm-ar`, and `llvm-ranlib` of a
  version that can read LLVM 23 bitcode.
- Every scripted config builds LLVM with `-O2 -DNDEBUG` (LLVM takes `NDEBUG` back out when
  assertions are on); coop's own code gets `-DNDEBUG` in `release` only.
- Releases ship both executables. The protocol is stateless, so a client can switch between them
  freely; the Rhombus library should offer that (and could replay a request that crashed `coop`
  on `coop-hardened`, to turn a crash or miscompile into an assertion message).
- Split debug info (`COOP_SPLIT_DEBUG_INFO`): on Linux, link with `-g`, then
  `llvm-objcopy --only-keep-debug` into `coop.debug`, then `--strip-all --add-gnu-debuglink`;
  this works with both ThinLTO and full LTO. On macOS, link with
  `-Wl,-object_path_lto,<path>` (a directory for ThinLTO) so `dsymutil` can find the LTO objects,
  produce `coop.dSYM`, then `strip -S` (written, untested). LLVM itself gets `-gline-tables-only`
  in `release` and `hardened` (see open question 2).
- macOS builds set `MACOSX_DEPLOYMENT_TARGET` (default: 13.0) for both LLVM and coop.
- **Linux `release` and `hardened` are fully static musl executables** (LLVM, libstdc++ or libc++, and libc all
  linked in), so it runs on any Linux distribution, glibc- or musl-based, with no libc version
  floor. Details:
  - Trap-only UBSan needs no sanitizer runtime, so musl's weak compiler-rt support doesn't matter
    here. The `test` config, which needs the UBSan runtime, stays on glibc.
  - musl's `malloc` is slow for allocation-heavy code like LLVM, so `coop` statically links
    mimalloc as the process allocator (`COOP_MIMALLOC`, on by default for musl): `build-llvm.sh`
    builds it (plain code, not LTO, baseline ISA) into the musl prefix, and coop links its
    `lib/mimalloc.o` as an ordinary object, so its `malloc`/`free`/... replace musl's. Measured:
    musl + mimalloc is 13–27% faster than plain musl and 5–6% faster than glibc.
    `build-llvm.sh` patches mimalloc's smallest block size from 8 to 16 bytes, so
    every allocation is 16-byte aligned, as with glibc and musl: clang assumes as much of
    `operator new`, and the `hardened` build's UBSan trapped on `new T[0]` otherwise.
  - Toolchain: the host's clang 23/`lld`/`llvm-ar` with
    `--target=<arch>-alpine-linux-musl --sysroot=<sysroot>` (`cmake/musl-toolchain.cmake`), where
    the sysroot is the pinned Alpine minirootfs plus `musl-dev`, `g++`, and `linux-headers`,
    installed by running the minirootfs's own `apk` through its musl dynamic loader (no container,
    no root; needs a host of the same architecture). Alpine's packaged clang (22 in 3.24) can't
    read LLVM 23 bitcode, so building inside an Alpine container is out. The toolchain file leaves
    `CMAKE_SYSTEM_NAME` unset, so LLVM builds its native tablegen with the plain host clang.
  - `LLVM_DEFAULT_TARGET_TRIPLE` is the `-linux-gnu` triple, so `Info` doesn't report a musl
    default triple to clients; `LLVM_HOST_TRIPLE` (the process triple) is the honest
    `<arch>-unknown-linux-musl`.
  - The test suite runs against the `release` binary too, which covers the musl/mimalloc build
    that the glibc `test` build doesn't.

### Benchmark and reference numbers

`scripts/bench.py` times `Compile` requests through the protocol (run it under `hyperfine` to
compare builds). The usual input is `.llvm/bench/ScalarEvolution.bc`: LLVM's
`ScalarEvolution.cpp` compiled to bitcode at `-O0` without `optnone`. On an 8-core aarch64 Linux
VM (Apple silicon), with three `default<O2>` requests compiling it to an AArch64 object, and 300
requests of a tiny module (per-request overhead):

| build | 3 × large | peak RSS | 300 × tiny |
|---|---|---|---|
| `dev` (Fedora's `libLLVM`) | 8.28 s | 446 MiB | 0.83 s |
| `release` | 9.09 s | 469 MiB | 0.85 s |
| `hardened` | 24.9 s | 500 MiB | 1.64 s |

The original single release configuration was ~3.5× slower than `dev`: LLVM's assertions cost
×2.0, `-Os` ×1.5, and trapping UBSan ×1.5; hence `-O2` everywhere and two executables. About 17%
of an assertion build's profile is the legacy pass manager re-verifying preserved analyses after
every codegen pass. On the same machine, LLVM prefixes build in 5–10 minutes; coop's ThinLTO
links take ~1:40 and 3.8 GB (`release`) and ~2:15 and 5.1 GB (`hardened`); the stripped
executables are 118 MB and 147 MB (23 MB and 31 MB as `.tar.xz`).

## Testing

- End-to-end tests in Python 3 using only the standard library (`unittest`), so they run on every
  CI runner without installing anything. `tests/coop_client.py` is an *independent* implementation
  of the protocol, written from `docs/protocol.md`, which double-checks the spec against the C++.
- A fixture (`tests/harness.py`) starts `coop` (path from the `COOP` environment variable, set
  by CTest), sends requests, and checks responses; it sends stderr to a temporary file (which
  can't block `coop`) and fails any test whose stderr contains a UBSan report (`runtime error:`),
  and the client reports crashes with the stderr tail. `coop` defines `__ubsan_default_options`
  (stack traces, exit status 4, and `abort_on_error=0`, without which Apple's runtime aborts
  instead), so no `UBSAN_OPTIONS` is needed.
- The hidden `-coop-test-hook=<stdout|fatal-error|abort|ubsan>` option makes `coop` misbehave
  at the start of every request, so the tests can check stdout protection and how each kind of
  crash is reported.
- Test modules are textual IR in the test files themselves (textual IR is accepted, so no
  `llvm-as` is needed); the bitcode path is exercised by round trips through `Optimize`'s bitcode
  output rather than by checked-in `.bc` files.
- Compiled output is checked by object-file magic/format and by looking for expected symbols and
  instructions in assembly output, for several targets (x86_64, aarch64, riscv64, wasm32, at least).
- `ctest` runs the Python suite; CI runs it and the Rhombus suite against the `test`, `release`,
  and `hardened` builds on every platform (the Rhombus suite in jobs of its own, against cached
  builds).
- Stress tests (`tests/test_stress.py`): frames larger than the 16 MiB that coop's
  buffers keep, in both directions; 3000 functions, 300 linked modules, and 20000 diagnostics in
  one request; and 330 rounds of every request kind in one process, checking that resident
  memory doesn't grow after warming up (peak memory, on Linux, for the large requests, since
  mimalloc returns freed memory lazily). About 4 s on `release` and 9 s on `test`.
- Fuzzing (local only, not in CI): `coop-fuzz`, built by the `fuzz` preset (`test`
  plus `COOP_FUZZ=ON`, with ASan and libFuzzer), runs `respond` in-process on each input and
  checks that the response is well-formed per the spec and isn't `internal_error`. It swaps
  LLVM's IR parsers for a fixed set of textual-IR stand-in modules (a module must be one byte
  selecting one) and allows only a fixed set of pipelines, so that it stays in coop's code;
  target specs, models, linking, optimization, and codegen are real, except that it turns away
  the target specs, ABIs, and models that LLVM is known to report fatal errors for.
  `fuzz/make-corpus.py` writes ~1,200 seed requests and a dictionary;
  [`fuzz/README.md`](fuzz/README.md) has the commands. The last round before the 2026-12-03 checks policy found nothing in ~45M requests
  (15 minutes, 7 workers, ~11k requests/s each); coverage of coop's code had leveled off at
  1,575 edges.
- The Rhombus library has its own `raco test` suite (`rhombus/coop/coop/tests`, 124 checks) that
  runs against the `coop` that `COOP` names: `COOP=build/test/coop raco test
  rhombus/coop/coop/tests`, or `scripts/ci/test-rhombus.sh build/test/coop`, which also installs
  the library if needed. `rhombus/coop/coop/tests/fake-coop.sh` stands in for a misbehaving `coop` (wrong protocol
  version, malformed response, a crash, no answer).

## CI

One workflow, `.github/workflows/ci.yml` (on pushes to `main`, pull requests, by hand, and
weekly). It stays thin: the work happens in scripts that also run outside of GitHub Actions
(`scripts/ci/`, plus `build-llvm.sh`), so a container can rehearse a Linux job.

- Runners: `ubuntu-24.04` (x86_64), `ubuntu-24.04-arm` (aarch64), `macos-15` (aarch64).
- Toolchains (`scripts/ci/install-toolchain.sh`): on Linux, clang, lld, and LLVM's binutils from
  apt.llvm.org in the major version `CI_CLANG_MAJOR` (23, in `scripts/versions.sh`), with
  compiler-rt's UBSan runtime, put first on `PATH`; on macOS, Xcode's clang and `ld` plus Ninja (or
  Homebrew `llvm@23` with `-Wl,-lto_library,...`, if Apple's toolchain causes trouble).
- Jobs, each one per (platform, config), so 9 of each:
  - `llvm` looks up its prefix in the cache and only installs the toolchain, builds the prefix,
    and saves it on a miss.
  - `coop` waits for all the `llvm` jobs but runs unless the run was cancelled. It looks up its
    build in a second cache (`scripts/ci/coop-cache.sh`), keyed on the LLVM
    prefix's key plus everything that goes into coop or decides whether it passes: `src/`, the
    CMake files, `tests/`, the scripts that check and package it, and the workflow, but not the
    Rhombus library. On a miss (and in every scheduled run, so that changes to the runners don't
    go unnoticed for long) it restores the prefix, builds with the config's preset, runs the
    Python suite with `ctest`, and, for `release` and `hardened`, runs
    `scripts/ci/check-executable.sh` (Linux: no `PT_INTERP` or `PT_DYNAMIC`, a
    `.gnu_debuglink`, and coop's own DWARF in `<exe>.debug`; macOS: only `/usr/lib` and
    `/System/Library` libraries, a valid code signature after `strip`, and a `<exe>.dSYM` with
    the executable's UUID and coop's own DWARF) and `scripts/ci/package.sh`. The checks and the
    tests run whenever the build succeeded, so one failure doesn't hide the other's results;
    packaging and saving the build to the cache need them all to pass. On a hit it restores the
    cached build instead. Either way it uploads the packages.
  - `rhombus` restores the `coop` job's build from the cache and runs the
    Rhombus library's tests against it with `test-rhombus.sh`, after `install-racket.sh` installs
    the official Rhombus 1.1 release's "Rhombus + Racket minimal" distribution (Racket 9.3,
    prebuilt `rhombus-lib`, no docs; on macOS, copied out of the `.dmg` with `hdiutil` and
    `ditto`; pinned with SHA-256s in `install-racket.sh`, not `versions.sh`, whose hash is in
    every LLVM cache key). If a `coop` job failed, there is no build to restore, so its `rhombus`
    job fails too. Nothing builds the Rhombus docs, which would need the full distribution.
  - `packages` (one per platform) restores the `release` and `hardened`
    builds, makes the Rhombus library's packages (`scripts/ci/racket-packages.sh`; see
    [Releases](#releases)), installs them into the pinned Rhombus release from a local catalog,
    checks that `coop.Process` finds the bundled executables (`scripts/ci/check-bundled.rhm`),
    and runs the library's tests against them (`scripts/ci/test-racket-packages.sh`). It
    uploads the executables' packages from every platform and the source packages from x86_64
    Linux.
  - `release` (one, only for tags `v*`) needs all the others, downloads every artifact, and
    makes a draft GitHub release (`scripts/ci/release.sh`); see [Releases](#releases).
  So a change to the Rhombus library alone runs only quick `llvm` and `coop` jobs (lookups, a
  cache restore, uploads) before the `rhombus` and `packages` jobs.
- Packages (`package.sh`): `<exe>-<arch>-<os>.tar.xz` (just the executable) and
  `<exe>-<arch>-<os>-debug.tar.xz` (just `<exe>.debug` or `<exe>.dSYM`, so extracting both into
  one directory puts the debug info where debuggers look), with `<arch>` `x86_64` or `aarch64`
  (also on macOS) and `<os>` `linux` or `macos`. Each archive is uploaded unzipped
  (`actions/upload-artifact@v7` with `archive: false`), so it is an artifact of its own, named
  after the file; 12 per run.
- Caching of LLVM prefixes (`scripts/ci/llvm-cache.sh`, which the `llvm` and `coop` jobs both call
  so they agree on keys and paths): `actions/cache/restore` + `actions/cache/save`, split so that a built prefix is
  saved even if later steps fail. The key is `llvm-<epoch>-<config>-<os>-<arch>-<toolchain>-<hash>`,
  where the hash covers `build-llvm.sh`, `make-musl-sysroot.sh`, `versions.sh`, and the musl
  toolchain file and UBSan ignore list; the toolchain is clang's major version on Linux (patch
  releases read each other's bitcode, and apt.llvm.org replaces them), taken from
  `CI_CLANG_MAJOR` rather than from the installed clang so that jobs can compute keys without
  installing it, and Apple's full clang build number on macOS. Musl prefixes are cached together with the sysroot they were built against,
  whose Alpine packages aren't pinned. The `llvm` jobs only check that an entry exists
  (`lookup-only`), except in the weekly run, which downloads every entry so none goes 7 days without
  an access (GitHub's eviction rule). The nine entries took 4.0 GB of the 10 GB
  per-repository budget in the first runs (289–698 MB each on Linux, musl prefixes with their
  sysroot; 328–545 MB on macOS), leaving room for stale entries after a key change; building a
  prefix from scratch took 22–48 minutes on the Linux runners and 51–75 on `macos-15`. If eviction or size
  still bites, switch to storing prefixes as release assets or OCI artifacts on GHCR.
- Caching of coop builds (`scripts/ci/coop-cache.sh`): the key is
  `coop-<epoch>-<the LLVM key without its prefix>-<hash>`, and an entry holds the executable plus,
  for `release` and `hardened`, the two archives (so a run that reuses a build can still upload
  them). Estimated per platform from local sizes: `test` ~150 MB (unstripped, zstd), `release`
  ~110 MB, `hardened` ~130 MB, so ~1.2 GB per change to coop across the three platforms. Stale
  entries are never accessed again, and a job that saves a new entry has restored its LLVM prefix
  first, so GitHub's least-recently-used eviction should drop stale coop builds before prefixes.
- CI doesn't build the `dev` preset.
- Concurrency: one run per ref; a newer run cancels an older one only for pull requests, since
  cancelling a run on `main` would throw away LLVM builds about to be cached.
- Workflows are checked locally with `actionlint`, and shell scripts with `shellcheck`
  (`.shellcheckrc` lets it follow `versions.sh`). Claude can't push, so every CI change needs the
  user to push and report back; plan for a few round trips.
- Known risk: the `coop` jobs must compute the same key as the `llvm` job of their platform. If a
  runner-image rollout changes Xcode between the two jobs of one run, the macOS `coop` job misses
  the cache; pin Xcode (`DEVELOPER_DIR`) if that happens.

## Releases

**[`RELEASING.md`](RELEASING.md) is the procedure**; this is the
design behind it.

- Versions: coop's version (`CMakeLists.txt`, reported by `Info`) is also every Rhombus
  package's, so it must be a valid Racket version (`0.1`, not `0.1.0`); the packages require it
  of each other, and `scripts/ci/check-version.sh` checks that they agree (and that a release's
  tag is `v<version>`).
- A tag `v<version>` makes CI's `release` job create a draft GitHub release with the 12 archives,
  the 9 Racket packages (each with its `.CHECKSUM`), `coop-catalog-<name>.tar` (a local catalog
  of those packages, with relative sources, for trying a release with one download; the job
  tests it first), and `SHA256SUMS`; the user publishes it.
- Packages: `coop-lib` depends, with `#:platform`, on `coop-x86_64-linux`, `coop-aarch64-linux`,
  and `coop-aarch64-macosx` (platforms as `system-library-subpath` names them), each holding the
  `release` executable in a collection of the package's name; the optional `coop-hardened`
  package depends on `coop-hardened-<platform>` the same way. `scripts/racket-binary-package.sh`
  makes them (deps `base`; a license expression for coop and the third-party code). They are zip
  archives (GitHub refuses files over 100 MB, so not git), and `raco pkg` keeps the executable
  bit when it unpacks them. Every package, `coop-lib` and `coop` included, is served from the
  latest release (`releases/latest/download/<package>.zip`), so a release moves them together.
- `coop-lib` requires `base` 9.3 and `rhombus-lib` 1.1 (what CI tests), and the coop packages of
  its own version. Raising the minimums needs version exceptions in the catalog for the dropped
  Racket versions, pointing at the last release that supports them.
- License notices: `coop -licenses` prints coop's `LICENSE` and the texts in `licenses/` that
  apply to the build (LLVM, its regex library, xxHash, and Unicode data; musl and mimalloc in
  musl builds), which CMake embeds at configure time; so a bare executable carries the notices
  that LLVM's legacy license, the BSD licenses, the Unicode license, and MIT require of binary
  copies.
- Development installations: `coop-lib`'s platform dependency would make a full `raco setup`
  fail before the packages are published, so `scripts/link-dev-coop.sh` installs local builds as
  those packages (linked, with symbolic links to the executables). CI's `test-rhombus.sh`
  installs `coop-lib` with `--deps force` instead.

## Rhombus library

**The Scribble docs (`rhombus/coop/coop/scribblings/coop.scrbl`) are the authoritative reference**;
this is a summary of the design.

- Packages `rhombus/coop-lib` (implementation, collection `coop`; depends only on `base` and
  `rhombus-lib`) and `rhombus/coop` (tests and docs), laid out like the Pille repo. No package
  named `coop` or `coop-lib` exists in the catalog.
- `coop-lib/coop/private/`: `wire.rhm` (an `Encoder` over a byte-string port and a bounds-checked
  `Decoder` whose failures throw `coop.Failure`), `types.rhm` (enums, result classes, exceptions,
  and the enums' encodings), `process.rhm` (`coop.Process` and the request codecs); `main.rhm`
  re-exports them. The library is `#lang rhombus/static`; the tests are dynamic Rhombus.
- `coop.Process(~executable, ~hardened, ~args, ~stderr)`: the executable comes from
  `~executable`, else `COOP` (`COOP_HARDENED` with `~hardened`), else the package for the
  platform (`coop-<platform>`, or `coop-hardened-<platform>`, in a collection of the same name;
  see [Releases](#releases)), else `coop` (`coop-hardened`) on `PATH`, made absolute once. The subprocess runs in a new process group under its own custodian
  (with `subprocess.current_custodian_mode` `#'kill`), a child of the custodian that was current
  when the `Process` was constructed, also for restarts that another thread's request triggers
  (otherwise shutting down that thread's custodian would kill a shared subprocess); once the
  creator's custodian is shut down, requests fail. A thread drains stderr into a 64 KiB tail
  (and optionally echoes it to a port). The constructor and every restart send `Info` and check
  the protocol version against its frozen prefix.
- One request at a time per process, by a semaphore; a request that escapes mid-exchange (e.g., a
  break) kills the subprocess, since the stream is out of sync. The end of the response stream
  (EOF, a short frame, or a failed write) is `coop.Crash` (exit status, stderr tail); the next
  request restarts transparently. `close()` closes stdin and waits; later requests fail.
  `kill()` kills the subprocess without closing the `Process`: an in-flight request gets `Crash`,
  and otherwise the next request restarts.
- Methods: `info()`, `targets()`, `describe_target(~triple, ~cpu, ~features)`, `optimize(modules,
  ...)`, `compile(modules, ...)`, with keyword arguments for every protocol field. Modules are one
  or a list of bitcode (`Bytes`) or textual IR (`String`); features are a string or a list.
  Tri-state options (`option<bool>`) take `#'default` for absent; models take `#false`.
  `optimize` sends no target spec when triple, CPU, and features are all empty (the only
  difference from an empty spec is an error); `compile` includes the optimization step when any
  of its options is given (an empty pipeline if only `~preserve` or tuning options are).
- Results are classes (`Info`, `Target`, `TargetDescription`, `Feature`); `optimize` and
  `compile` return `Optimized`/`Compiled` (the latter with the final module, if
  `~final_module` asked for it), which carry the response's diagnostics (the three
  query kinds never have any, and the library drops theirs). Text results (textual IR, assembly)
  are decoded leniently into strings; bitcode and objects stay byte strings.
- Exceptions: `coop.Failure` (extends `Exn.Fail`; executable not found, version mismatch,
  malformed response, closed process), `coop.ErrorResponse` (code, `coop`'s message,
  diagnostics), and `coop.Crash` (exit status, stderr tail; its message leaves out the frames of
  LLVM's stack traces, which otherwise bury the `LLVM ERROR:` line).
- Not done: replaying a crashed request on `coop-hardened` (the docs mention the option of using
  one), a pool of processes, timeouts.

## Risks

1. **Monolithic LTO link of all of LLVM. (Materialized; resolved by switching to ThinLTO.)** The
   full-LTO link peaks at **20.6 GB** of RSS and takes about 7 min on 8 cores (16.9 GB with
   LLVM at `-g0`). Standard public-repo runners have 16 GB (Linux) and 7 GB (`macos-15`); the
   largest GitHub-hosted macOS arm64 runner (`macos-15-xlarge`, paid) has 14 GB. Fewer LLVM
   *components* wouldn't help: the link is demand-driven per archive member, and 83% of LLVM's
   bitcode (937 of 1128 MB) is pulled in anyway, through `InitializeAll*` (every target's whole
   codegen: 414 MB) and `PassBuilder`'s textual pipeline parser (every pass). ThinLTO needs
   4.9 GB with 8 backend jobs (3.4 GB with 3) and makes `coop` ~10–12% slower. If full LTO is
   wanted again: fewer *targets*, paid larger runners, or a self-hosted runner.
2. **UBSan findings in LLVM itself.** A full-UBSan LLVM may trip on LLVM bugs in code paths `coop`
   exercises. Handle with LLVM's ignore list plus a project-local one, documenting every entry.
3. **CI iteration latency**, since only the user can push.
4. **LLVM's own state across requests.** coop's statelessness rests on LLVM keeping nothing
   between requests beyond the `LLVMContext` and `TargetMachine` that coop drops. Fuzzing found
   one exception (the SPIR-V subtarget writing to `-spirv-ext`, now undone before each
   request); others would show up as fuzzer findings that don't reproduce alone, or as results
   that change across `test_stress.py`'s rounds, which compare every response with the first
   round's.

## Open questions

Defaults in bold are what sessions do until the user says otherwise. (Answered questions were
removed; their answers are in the design sections above.)

1. Which targets go in the builds? **All of them** (LLVM's `all`). Measurements don't force a
   cut, now that releases use ThinLTO.
2. Debug info in `release`: **line tables for LLVM, full `-g` for coop's own code**, or full `-g`
   everywhere, or none for LLVM? Measured: LLVM's line tables add 18% to the full-LTO link's peak
   RSS (20.6 vs 16.9 GB) and make `coop.debug` 169 MB instead of 22 MB; the stripped binary is
   the same either way.
3. Is the GitHub repo public? Free `ubuntu-24.04-arm` runners and the larger free Linux runner
   sizes are for public repos. **Assume public.**

## Roadmap

Each session should end with everything committed, building, and its tests passing.

Sessions 0–9 are done: repository and plan, build infrastructure, protocol foundation, target
queries, modules and `Optimize`, `Compile`, CI (LLVM builds and caching; coop builds, tests, and
artifacts; then cached coop builds, the `rhombus` and `packages` jobs, and draft releases), the
Rhombus library, and hardening (fuzzing, stress tests, README). What is left of them:

### First release — waiting on the user
- [ ] User pushes and reports on CI since its last reported run (the cached coop builds and the
      `rhombus` jobs, license notices, the Rhombus packages and their `packages` jobs, draft
      releases with the catalog archive, checkout credentials, and the checks policy, also
      for relocation and code models).
- [ ] User pushes a prerelease tag (`v<version>-test`) to try the `release` job.
- [ ] First release, and registering the packages in the catalog (see `RELEASING.md`).

### Backlog (unscheduled ideas)
- Pass timing and statistics in responses. (Optimization remarks already come back as
  diagnostics when coop's command line enables them, e.g. `-pass-remarks=inline`; choosing them
  per request would be new.)
- Several outputs from one `Compile` (e.g., object + assembly).
- More `codegen_options` when a client needs them: float ABI, exception model, emulated TLS, split
  DWARF, stack-size sections, `-mtune`-style tuning CPU. Until then, LLVM's defaults for the
  triple apply (plus module flags and function attributes, which cover much of this).
- Parallel codegen by module splitting inside one request (conflicts with single-threading; probably
  better done by the client).
- Bitcode/IR utilities: disassemble bitcode to text, strip debug info.
- Find out why `release` is ~12% slower than Fedora's `libLLVM` on the benchmark;
  consider PGO for the release LLVM builds, trained on a representative workload.
- More hosts (x86_64 macOS, Windows).
- Structured pipelines, if text proves too limiting: LLVM has no data-level pass registry besides
  the text grammar, and its presets (`default<O2>`, ...) overwrite the vectorization tuning
  options from the level, so the alternative would be a preset (kind, level, tuning options)
  built through the C++ API, plus text pipelines at extension points (as `opt -passes-ep-*`
  does) or after it.
- Memory after large requests: mimalloc keeps freed memory for a while, so a musl
  `coop` that handled a 24 MiB module stays at ~230 MB resident (`MIMALLOC_PURGE_DELAY=0`: 134 MB;
  glibc's `test` build: 137 MB) until later requests reuse it. Bounded and not growing, so left
  alone; if clients keep many idle processes, call `mi_collect` after a large request, or set
  mimalloc's purge options at startup.
- More fuzzing: a structure-aware mutator (decode, mutate fields, re-encode) instead of byte
  mutations guided by a dictionary; fuzzing LLVM's pipeline-text parser through coop (a short
  unguided run against the system LLVM found nothing); triples beyond the sweep of
  architecture × OS × object format (vendors, environments, versions, subarchitectures).
- UEFI target specs (see the 2026-12-04 log): reject ARM and Thumb UEFI, 32-bit x86 UEFI (or
  just its objects), and x86-64 UEFI with a format other than COFF, after a sweep of UEFI
  triples with ordinary modules.
- A thread-local stand-in module for `coop-fuzz`, so it exercises `checkThreadLocals` (the
  targets without TLS would then need entries in `fuzz/known-fatal-errors.cpp`).
- `DescribeTarget`'s CPU list for RISC-V includes the other XLEN's CPUs and those only for
  tuning, which a target spec for that triple can't use; it could leave them out, or
  mark them.
- The Rhombus library's "not done" list: a pool of processes for parallel clients; a timeout
  per request (a pass that never finishes hangs a process today); optionally retrying a request
  that crashed `coop` on `coop-hardened`, to turn a crash into a message.

## Session log

Newest last. The entries for sessions 0–9 and their follow-ups (2026-11-28 to 2026-12-03) were
removed once their work was done; the design sections above keep what they decided, and this
file's git history has them in full.

### 2026-12-04: relocation and code models under the checks policy

- The user decided that the relocation- and code-model checks follow the policy of 2026-12-03
  (open question 4, now removed). Measured with a copy of coop without the checks: every pair of
  relocation and code models, on 56 triples (every architecture with a code generator, plus
  Darwin, Windows, AIX, z/OS, and x32 variants), compiling six modules (arithmetic, globals,
  calls, a switch, floating point, TLS) to objects and assembly, against `dev` (Fedora's
  release `libLLVM`, standing in for `release`) and `test` (~25k requests each).
- What stays checked: ROPI/RWPI outside ARM and Thumb ELF (quietly compiled by release builds,
  and a segfault on i686 Linux); the large code model on 32-bit x86, and medium and large on
  32-bit PowerPC ELF (assertions in `test`, quietly compiled by `release`). Everything else that
  coop rejected is a fatal error in release builds: tiny and kernel models nearly everywhere,
  AArch64's, LoongArch's, and XCore's own rules, and non-PIC on AIX when making the
  `TargetMachine`; AIX's medium model at the first TOC access (code without one compiles
  correctly). `fuzz/known-fatal-errors.cpp` keeps them from the fuzzer (`avoidFatalModels`);
  a 4-minute round with 7 workers (17M requests) found nothing.
- New findings of the sweep, all fatal errors in release builds and so left to LLVM (listed in
  `docs/protocol.md`): AArch64's large model with non-local-exec TLS; x32's large model with
  calls (and more with PIC); MSP430's PIC with jump tables; z/OS's PIC with TLS. M68k isn't in
  LLVM's `all`, so its rule went away.
- Not a model problem: `thumbv7m-apple-macho` (ARM Mach-O without an OS) with thread-local
  variables fails an assertion in `test` ("Only ELF implemented here") and compiles quietly in
  release builds, for every model; see the next entry.

### 2026-12-04: thread-local variables

- A sweep of thread-local variables (general-dynamic, local-exec, initial-exec, external, and
  unused; static and PIC; objects and assembly) on the 2,222 triples that coop accepted out of
  48 architecture names × 22 operating systems × 4 object formats found 267 where a release
  build crashes (unreachable code or a segfault) or `test` fails an assertion that release
  builds skip. Now `Compile` rejects thread-local variables that remain after the pipeline
  (`checkThreadLocals`) for UEFI with COFF, R600, z/OS, emulated TLS on AMDGPU and SPIR-V, ARM
  and Thumb Mach-O for an OS other than Darwin and Windows (without emulated TLS), and AArch64
  where Mach-O and Darwin don't go together or big-endian Darwin. Targets with no TLS at all
  (NVPTX, AVR, BPF, Lanai, MSP430, AMDGPU) report `Cannot select`, which stays LLVM's.
- Found along the way, and not about TLS: UEFI triples are broken for more than TLS. ARM and
  Thumb UEFI fail an assertion in `test` for any module (MCAsmInfo and the triple disagree on
  exception handling) and segfault in release builds when writing objects; `i386-unknown-uefi`
  segfaults writing objects; and `x86_64-unknown-uefi-elf` asserts that UEFI is COFF only (and
  segfaults in release builds). The object-format rule should reject these; see the backlog.

### 2026-12-06: the final module from `Compile`

- `Compile` takes an `option<u8> final_module` after `codegen` (absent, or `Optimize`'s
  formats: 0 bitcode, 1 textual IR) and then returns an `option<bytes> final_module` after the
  output: the module as code generation left it (atomics expanded, intrinsics and the stack
  protector lowered, CodeGenPrepare's changes). Not verified. The Rhombus library's `compile`
  takes `~final_module` (`#'bitcode`, `#'text`, or `#false`) and `Compiled` has a
  `final_module` field; the Python client's `Response` gets a `final_module` attribute.
- Found on the way: the bitcode writer, given a `raw_svector_ostream`, appends straight to its
  vector and backpatches block lengths by word offsets from the vector's start, so bitcode that
  starts at an offset that isn't a multiple of 4 fails an assertion in `test` and comes out
  corrupt in release builds (Fedora's `libLLVM`: "Invalid bitcode signature" on reload).
  `Optimize`'s bitcode had always started at offset 4 of the payload, by luck; `writeModule` now
  writes bitcode into a buffer of its own and copies it (one copy of the bitcode per request).
- Sweep: 42 architectures × 5 modules (arithmetic, an atomic, `sspreq`, `llvm.memcpy`, a switch)
  × object/assembly × `-O0`/`-O2`, wherever the compile succeeds without the option: the output is
  unchanged, and the final module as bitcode loads and verifies again (`test` and `dev`), with
  the same textual IR as the text format. `coop-fuzz`'s corpus has Compile requests with the
  final module, and its response check decodes it; a 4-minute round with 7 workers (18M
  requests) found nothing.

