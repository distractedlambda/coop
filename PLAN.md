# COOP plan

This is the working plan for COOP ("Codegen Out Of Process"). It is meant to be read at the start
of every working session and updated at the end of it.

**How to use this file**
- Start a session by reading this whole file, then pick the first session in the
  [roadmap](#roadmap) whose status is not `done` (unless the user asks for something else).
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
  and coop alike), and that runs the test suite. LLVM builds are cached. (Session 1 replaced the
  original plan of one binary with full LTO, assertions, trapping UBSan, and `-Os`; see the
  session log.)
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

## Repository layout (draft)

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
  per-request global state. Some LLVM code writes to `cl::opt`s itself (session 9 found the SPIR-V
  subtarget changing `-spirv-ext` per vendor), so `main` records the command-line values of those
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
  (Session 4 implemented loading, linking, and reconciliation in `src/modules.cpp`, as specified
  under "Modules" in `docs/protocol.md`.)
- **Target resolution** (shared by the target, optimize, and compile requests; `src/target.cpp`
  since session 3, specified under "Target specs" in `docs/protocol.md`): a *target spec* of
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
  (`fuzz/known-fatal-errors.cpp`). Every finding stays written down either way. Session 5's
  relocation- and code-model checks predate this policy (open question 11).

### Source structure

- `wire.{h,cpp}`: frame I/O and a bounds-checked reader/writer for the primitive encodings. The
  reader's failures are sticky (reads after one return zeros), so a handler decodes a whole
  request and checks once.
- `protocol.{h,cpp}`: protocol constants (kinds, error codes, severities, exit statuses),
  `RequestError` (an `llvm::ErrorInfo` with an error code), and the handler interface
  (`RequestContext`: the request's reader, a writer for the result, the diagnostics list).
- `server.{h,cpp}`: the request loop, dispatch by kind, response assembly (`respond`, which the
  fuzzer calls too), and the hidden `-coop-test-hook` that misbehaves on purpose for the tests.
- `options.{h,cpp}` (session 9): the `cl::opt`s that LLVM changes while working, recorded from the
  command line and restored before each request.
- `fuzzing.h` (session 9): what a `COOP_FUZZING` build (only `coop-fuzz`) substitutes for LLVM's
  IR parsers and arbitrary pipelines (implemented in `fuzz/stand-ins.cpp`), and the requests
  that LLVM is known to report fatal errors for, which it keeps from LLVM
  (`fuzz/known-fatal-errors.cpp`).
- `modules.{h,cpp}`: decoding `modules`, loading, linking, verification, triple/data-layout
  reconciliation (session 4).
- `optimize.{h,cpp}`: decoding `optimize_options`, internalizing, and running a pipeline, shared by
  `Optimize` and `Compile` (session 4).
- `target.{h,cpp}`: target-spec decoding and resolution (session 3), and `TargetMachine`
  construction, including the module-flag defaults and the checks of relocation and code models
  that keep LLVM from reporting fatal errors for ones a target lacks (session 5).
- `diagnostics.{h,cpp}`: the context diagnostic handler, which appends to the response's
  diagnostics (respecting LLVM's remark filters) and keeps error diagnostics from exiting.
- `handlers/{info,targets,optimize,compile}.cpp`: one file per request kind.
- `main.cpp`: process setup (stdout protection, SIGPIPE, fatal-error handler, target
  initialization, `cl::opt` parsing).
- `scripts/bench.py` (session 5) replaced session 1's in-process `-coop-bench` mode: it times
  `Compile` requests through the protocol.
- LLVM builds with `-fno-rtti` and `coop` must match; use `llvm::Error`/`Expected` instead of
  exceptions (`-fno-exceptions`).

## Protocol

**[`docs/protocol.md`](docs/protocol.md) is the authoritative spec** (since session 2) for the
transport, exit statuses, encoding, framing, responses, diagnostics, error codes, versioning, and
every request kind (all five since session 5). The encoding and message sections below are the
original draft, kept for history.

### Encoding (superseded by `docs/protocol.md`)

- All integers little-endian. Primitives: `u8`, `u32`, `i32`, `u64`; `bool` = `u8` 0/1.
- `bytes` = `u32` length + raw bytes; `string` = `bytes` holding UTF-8.
- `list<T>` = `u32` count + elements; `option<T>` = `u8` 0 (absent) or 1 followed by `T`.
- Enums are `u8`. Structs are their fields in order; no padding, no field tags.
- Every message is a *frame*: `u32` body length + body. Because the frame length is read first,
  a body that fails to decode yields an error response without desynchronizing the stream.
- `u32` lengths cap a frame at 4 GiB, which is plenty for bitcode; revisit if that proves wrong.

### Messages (superseded by `docs/protocol.md`)

```
request  = u8 kind, <kind-specific fields>
response = u8 status (0 = ok, 1 = error), list<diagnostic>, <payload>
  ok payload    = <kind-specific fields>
  error payload = u8 error_code, string message

diagnostic = u8 severity (error, warning, remark, note), string message
```

Error codes (draft): malformed request, unknown request kind, invalid module (parse failure),
link failure, verification failure, unknown/unsupported target, invalid target spec (CPU/features),
data-layout/triple mismatch, invalid pass pipeline, codegen failure.

### Request kinds (superseded by `docs/protocol.md`)

Common structures:

```
target_spec = option<string> triple, string cpu ("" = default, "native" = host), string features
modules     = list<bytes> (primary first), bool link_only_needed
```

1. **`Info`** → `u32 protocol_version`, `string coop_version`, `string llvm_version`,
   `string process_triple`, `string default_target_triple`, `string host_cpu`,
   `list<string> host_features` (as `+feat`/`-feat`). The Rhombus library sends this first and
   refuses to proceed on a protocol-version mismatch.
2. **`ListTargets`** → `list<{string name, string description, bool has_target_machine}>` for
   every registered target.
3. **`DescribeTarget`** (`target_spec`) → `string normalized_triple`, `string target_name`,
   `u8 object_format`, `string data_layout`, `u32 pointer_size_bits` (address space 0),
   `bool little_endian`, `list<{string name, string description}> cpus`,
   `list<{string name, string description}> features`, and `list<string> enabled_features` (the
   effective features for the spec's CPU and feature string). Clients can derive anything else
   about type sizes/alignments from the data layout string.
4. **`Optimize`** (`modules`, `option<target_spec>`, `optimize_options`, `u8 output_format`) →
   `bytes module`. (Superseded by the spec since session 4, which dropped the vectorization
   options; see open question 9.)
   - `optimize_options` = `string pipeline` (new-PM textual pipeline, as for `opt -passes=`, e.g.
     `default<O3>`, `lto<O2>`; empty means "no passes", which makes `Optimize` a
     link-and-verify request), `option<list<string>> preserve` (if present, internalize every
     defined global except these, before the pipeline), and pipeline tuning options (loop
     vectorization, SLP vectorization, loop unrolling, loop interleaving, merge functions,
     `option<i32>` inliner threshold).
   - `output_format` = bitcode or textual IR.
   - Without a target spec, the pipeline runs with the module's triple if it has one (so TTI is
     accurate), else with no `TargetMachine`.
5. **`Compile`** (`modules`, `target_spec`, `option<optimize_options>`, `codegen_options`) →
   `bytes output`. (Superseded by the spec since session 5, which made the section options
   `option<bool>`s, left out float ABI, emulated TLS, and exception model, and takes models and
   the ABI from module flags when the request leaves them open.)
   - The optional optimize step avoids shipping bitcode back and forth when a client wants both
     (the protocol is stateless, so separate requests would resend the module).
   - `codegen_options` = `u8 output_kind` (object, assembly), `u8 opt_level` (none, less, default,
     aggressive), `u8 reloc_model` (default, static, pic, dynamic-no-pic, ropi, rwpi, ropi-rwpi),
     `u8 code_model` (default, tiny, small, kernel, medium, large), `bool function_sections`,
     `bool data_sections`, and room for a few more `TargetOptions` (float ABI, emulated TLS,
     exception model) when needed.
   - Codegen uses the legacy pass manager via `TargetMachine::addPassesToEmitFile`, which is
     still the supported path in LLVM 23.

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
  this works with both ThinLTO and full LTO (session 1). On macOS, link with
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
    `lib/mimalloc.o` as an ordinary object, so its `malloc`/`free`/... replace musl's. Measured
    in session 1: musl + mimalloc is 13–27% faster than plain musl and 5–6% faster than glibc.
    `build-llvm.sh` patches mimalloc's smallest block size from 8 to 16 bytes (session 5), so
    every allocation is 16-byte aligned, as with glibc and musl: clang assumes as much of
    `operator new`, and the `hardened` build's UBSan trapped on `new T[0]` otherwise.
  - Toolchain (works, session 1): the host's clang 23/`lld`/`llvm-ar` with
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
- Stress tests (`tests/test_stress.py`, session 9): frames larger than the 16 MiB that coop's
  buffers keep, in both directions; 3000 functions, 300 linked modules, and 20000 diagnostics in
  one request; and 330 rounds of every request kind in one process, checking that resident
  memory doesn't grow after warming up (peak memory, on Linux, for the large requests, since
  mimalloc returns freed memory lazily). About 4 s on `release` and 9 s on `test`.
- Fuzzing (session 9; local only, not in CI): `coop-fuzz`, built by the `fuzz` preset (`test`
  plus `COOP_FUZZ=ON`, with ASan and libFuzzer), runs `respond` in-process on each input and
  checks that the response is well-formed per the spec and isn't `internal_error`. It swaps
  LLVM's IR parsers for a fixed set of textual-IR stand-in modules (a module must be one byte
  selecting one) and allows only a fixed set of pipelines, so that it stays in coop's code;
  target specs, models, linking, optimization, and codegen are real, except that it turns away
  the target specs and ABIs that LLVM is known to report fatal errors for. `fuzz/make-corpus.py`
  writes ~1,200 seed requests and a dictionary; [`fuzz/README.md`](fuzz/README.md) has the
  commands.
- The Rhombus library has its own `raco test` suite (`rhombus/coop/coop/tests`, 124 checks) that
  runs against the `coop` that `COOP` names: `COOP=build/test/coop raco test
  rhombus/coop/coop/tests`, or `scripts/ci/test-rhombus.sh build/test/coop`, which also installs
  the library if needed. `rhombus/coop/coop/tests/fake-coop.sh` stands in for a misbehaving `coop` (wrong protocol
  version, malformed response, a crash, no answer).

## CI

One workflow, `.github/workflows/ci.yml` (on pushes to `main`, pull requests, by hand, and
weekly). It stays thin: the work happens in scripts that also run outside of GitHub Actions
(`scripts/ci/`, plus `build-llvm.sh`), so a container can rehearse a Linux job (session 6 did).

- Runners: `ubuntu-24.04` (x86_64), `ubuntu-24.04-arm` (aarch64), `macos-15` (aarch64).
- Toolchains (`scripts/ci/install-toolchain.sh`): on Linux, clang, lld, and LLVM's binutils from
  apt.llvm.org in the major version `CI_CLANG_MAJOR` (23, in `scripts/versions.sh`), with
  compiler-rt's UBSan runtime, put first on `PATH`; on macOS, Xcode's clang and `ld` plus Ninja (or
  Homebrew `llvm@23` with `-Wl,-lto_library,...`, if Apple's toolchain causes trouble).
- Jobs, each one per (platform, config), so 9 of each:
  - `llvm` looks up its prefix in the cache and only installs the toolchain, builds the prefix,
    and saves it on a miss.
  - `coop` waits for all the `llvm` jobs but runs unless the run was cancelled. It looks up its
    build in a second cache (`scripts/ci/coop-cache.sh`, session 7 follow-up), keyed on the LLVM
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
  - `rhombus` (session 7 follow-up) restores the `coop` job's build from the cache and runs the
    Rhombus library's tests against it with `test-rhombus.sh`, after `install-racket.sh` installs
    the official Rhombus 1.1 release's "Rhombus + Racket minimal" distribution (Racket 9.3,
    prebuilt `rhombus-lib`, no docs; on macOS, copied out of the `.dmg` with `hdiutil` and
    `ditto`; pinned with SHA-256s in `install-racket.sh`, not `versions.sh`, whose hash is in
    every LLVM cache key). If a `coop` job failed, there is no build to restore, so its `rhombus`
    job fails too. Nothing builds the Rhombus docs, which would need the full distribution.
  - `packages` (one per platform; session 7 follow-up) restores the `release` and `hardened`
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
  an access (GitHub's eviction rule). Compressed sizes (aarch64 Linux): `test` 254 MB, `release`
  317 MB, `hardened` 557 MB, the sysroot 63 MB, so the nine entries need about 3.5 GB of the 10 GB
  per-repository budget, leaving room for stale entries after a key change. If eviction or size
  still bites, switch to storing prefixes as release assets or OCI artifacts on GHCR.
- Caching of coop builds (`scripts/ci/coop-cache.sh`): the key is
  `coop-<epoch>-<the LLVM key without its prefix>-<hash>`, and an entry holds the executable plus,
  for `release` and `hardened`, the two archives (so a run that reuses a build can still upload
  them). Estimated per platform from local sizes: `test` ~150 MB (unstripped, zstd), `release`
  ~110 MB, `hardened` ~130 MB, so ~1.2 GB per change to coop across the three platforms. Stale
  entries are never accessed again, and a job that saves a new entry has restored its LLVM prefix
  first, so GitHub's least-recently-used eviction should drop stale coop builds before prefixes.
- Session 8's `rhombus` job (x86_64 Linux only, against a `dev` build with apt.llvm.org's
  `libLLVM`) gave way in session 7 to running the Rhombus tests in every `coop` job, and then to
  today's nine `rhombus` jobs against cached builds; CI no longer builds the `dev` preset.
- Concurrency: one run per ref; a newer run cancels an older one only for pull requests, since
  cancelling a run on `main` would throw away LLVM builds about to be cached.
- Workflows are checked locally with `actionlint`, and shell scripts with `shellcheck`
  (`.shellcheckrc` lets it follow `versions.sh`). Claude can't push, so every CI change needs the
  user to push and report back; plan for a few round trips.
- Known risk: the `coop` jobs must compute the same key as the `llvm` job of their platform. If a
  runner-image rollout changes Xcode between the two jobs of one run, the macOS `coop` job misses
  the cache; pin Xcode (`DEVELOPER_DIR`) if that happens.

## Releases

**[`RELEASING.md`](RELEASING.md) is the procedure** (since the session 7 follow-up); this is the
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

**The Scribble docs (`rhombus/coop/coop/scribblings/coop.scrbl`) are the authoritative reference**
(since session 8); this is a summary of the design.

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
  `compile` return `Optimized`/`Compiled`, which carry the response's diagnostics (the three
  query kinds never have any, and the library drops theirs). Text results (textual IR, assembly)
  are decoded leniently into strings; bitcode and objects stay byte strings.
- Exceptions: `coop.Failure` (extends `Exn.Fail`; executable not found, version mismatch,
  malformed response, closed process), `coop.ErrorResponse` (code, `coop`'s message,
  diagnostics), and `coop.Crash` (exit status, stderr tail; its message leaves out the frames of
  LLVM's stack traces, which otherwise bury the `LLVM ERROR:` line).
- Not done: replaying a crashed request on `coop-hardened` (the docs mention the option of using
  one), a pool of processes, timeouts.

## Risks

1. **Monolithic LTO link of all of LLVM. (Materialized; resolved by switching to ThinLTO.)** Measured in
   session 1 (8 cores, aarch64): the full-LTO link peaks at **20.6 GB** of RSS and takes about
   7 min; with `-g0` for LLVM it is still 16.9 GB. Standard public-repo runners have 16 GB
   (Linux) and 7 GB (`macos-15`); the largest GitHub-hosted macOS arm64 runner
   (`macos-15-xlarge`, paid) has 14 GB. So full LTO fits no free runner, and no GitHub-hosted
   macOS runner at all. Not mitigations after all:
   - Fewer *components*: the link is demand-driven per archive member, and unused libraries
     (OrcJIT, JITLink, ObjectYAML, PDB, ...) already contribute nothing. But 83% of LLVM's bitcode
     (937 of 1128 MB) is pulled in, through `InitializeAll*` (every target's whole codegen:
     414 MB) and `PassBuilder`'s textual pipeline parser (every pass, sanitizers included).
   - Debug info: dropping LLVM's line tables saves only 18% (above).
   What does fit: **ThinLTO** (4.9 GB with 8 backend jobs, 3.4 GB with 3, link 2.5–5.5 min, but
   ~10–12% slower `coop`), fewer *targets*, Linux larger runners (paid, needs a GitHub
   organization on Team), or a self-hosted runner (the user's Mac; on a public repo only for
   jobs that fork PRs can't trigger).
2. **CI LLVM build time.** Less of a concern than feared: on 8 cores, the `release` prefix builds
   in 6.5 min and `test` in 9.5 min (excluding `tools/`); expect roughly double on 4-core
   runners. Caching keeps this to cache misses anyway.
3. **Cache budget/eviction** (see CI): zstd-compressed prefixes are 0.44 GB (`test`) and
   0.46 GB (`release`, musl, full LTO) on aarch64 Linux, so nine prefixes should fit in 10 GB.
4. **UBSan findings in LLVM itself.** A full-UBSan LLVM may trip on LLVM bugs in code paths `coop`
   exercises. Handle with LLVM's ignore list plus a project-local one, documenting every entry.
5. **CI iteration latency**, since only the user can push.
6. **musl toolchain and performance. (Retired in session 1.)** The toolchain worked on the first
   try (static, no `PT_INTERP`, exceptions and trapping UBSan fine), and with mimalloc the musl
   build is the fastest of the three. The x86_64 sysroot, made the same way on an x86_64
   runner, built LLVM in CI (session 6); coop's link and tests against it are session 7's.
7. **Release-build performance. (Resolved.)** The original single release configuration was
   ~3.5× slower than an ordinary optimized LLVM on the benchmark: assertions ×2.0, `-Os` ×1.5,
   trapping UBSan ×1.5. Hence `-O2` everywhere and the separate `release`/`hardened` binaries.
8. **LLVM's own state across requests.** coop's statelessness rests on LLVM keeping nothing
   between requests beyond the `LLVMContext` and `TargetMachine` that coop drops. Session 9's
   fuzzing found one exception (the SPIR-V subtarget writing to `-spirv-ext`, now undone before
   each request); others would show up as fuzzer findings that don't reproduce alone, or as
   results that change across `test_stress.py`'s rounds, which compare every response with the
   first round's.

## Open questions

Defaults in bold are what sessions do until the user says otherwise.

1. Which targets go in the builds? **All of them** (LLVM's `all`). Session 1's measurements don't
   force a cut, now that releases use ThinLTO.
2. Debug info in `release`: **line tables for LLVM, full `-g` for coop's own code**, or full `-g`
   everywhere, or none for LLVM? Measured: LLVM's line tables add 18% to the full-LTO link's peak
   RSS (20.6 vs 16.9 GB) and make `coop.debug` 169 MB instead of 22 MB; the stripped binary is
   the same either way.
3. ~~Linux binary portability~~ (resolved 2026-11-28: Linux `release` builds are fully static
   musl executables; see [Builds](#builds)).
4. Is the GitHub repo public? Free `ubuntu-24.04-arm` runners and the larger free Linux runner
   sizes are for public repos. **Assume public.**
5. ~~Should CI also publish releases?~~ (resolved 2026-11-29: yes, as drafts that the user
   publishes; see [Releases](#releases).)
6. ~~Should CI run the Rhombus library's tests?~~ (resolved 2026-11-29: yes, against all nine
   builds, in the `coop` jobs, with an official Rhombus release rather than nightly snapshots, at
   the user's request.)
7. ~~How should CI do the release link, given that full LTO needs 17–21 GB?~~ (resolved
   2026-11-28: ThinLTO everywhere; it fits free runners and costs ~10–12% speed.)
8. ~~Should the release build trade some checking for speed?~~ (resolved 2026-11-28: `-O2`
   instead of `-Os`, and two binaries: `coop` without assertions or UBSan, and `coop-hardened`
   with LLVM assertions and trapping UBSan.)
9. ~~Per-request loop and SLP vectorization, and structured pipelines~~ (resolved 2026-11-28:
   pipelines are text only, warts and all). Background, for revisiting: in LLVM 23, parsing a
   preset (`default<O2>`, `lto<O3>`, ...) runs `setupOptionsForPipelineAlias`, which overwrites
   the pass builder's `LoopVectorization` and `SLPVectorization` tuning options from the level (on
   at O2/O3, as in clang) and then calls the same `build...Pipeline` function clang calls; the
   C API's `LLVMRunPasses` has the same problem. So requests can't control vectorization in a
   preset, except by spelling out the expanded pipeline (`opt -print-pipeline-passes`) or with
   the process-wide `-vectorize-loops=false`/`-vectorize-slp=false`. Otherwise text presets equal
   the C++ calls: `thinlto<>`/`lto<>` pass null summary indexes, which coop (no linker, no index)
   would pass anyway. LLVM has no data-level pass registry besides the text grammar, so a
   structured alternative would be a preset (kind, level, tuning options) built through the C++
   API, plus text pipelines at extension points (as `opt -passes-ep-*` does) or after it.
10. ~~Should the Rhombus library vendor `coop`?~~ (resolved 2026-11-29: yes, as a package per
    platform, served from the latest release; see [Releases](#releases).)
11. Should session 5's checks of relocation and code models follow the policy of 2026-12-03 too
    (see [Per-request processing](#per-request-processing))? Some of them guard only against
    LLVM's fatal errors (e.g., the tiny code model on x86-64), and others against assertions
    (e.g., i386 with the large model). **Leave them as they are**; the policy was stated for
    the fuzzer's findings. Likewise, the object-format rule for triples also rejects ~880
    combinations that are fatal errors, because telling them apart from the ~2,000 that crash
    or compile quietly would take a much more complicated rule.

## Roadmap

Each session should end with everything committed, building, and its tests passing.

### Session 0: repository and plan — `done`
- [x] MIT license, README, `.gitignore`.
- [x] This plan.

### Session 1: build infrastructure — `done`
- [x] Project `CLAUDE.md` (pointing at this plan; nothing machine-specific).
- [x] `scripts/versions.sh` (pins) and `scripts/build-llvm.sh` for `test` and `release`, with the
      settings above, on Linux and macOS (the macOS paths are written but untested).
- [x] `CMakeLists.txt` + `CMakePresets.json` (`dev`, `test`, `release`, `release-glibc`),
      applying matching sanitizer/LTO/debug-info flags and linking LLVM's components.
- [x] A skeleton `coop` (`src/main.cpp`) that initializes all targets, runs `default<O2>`, and
      emits an object file; it reads a module from stdin (or uses a built-in one), and
      `-coop-repeat=N` makes it a benchmark.
- [x] Built in `dev` (Fedora's LLVM 23.1.5), `test`, `release` (static musl), and
      `release-glibc`; the `test` build runs clean under UBSan for ten targets' codegen.
- [x] Measured build times, prefix sizes, the LTO link, binary sizes (session log). Risk 1
      materialized; see open question 7.
- [x] musl spike: works; musl + mimalloc is the fastest libc option (session log; risk 6).
- [x] Recorded the local prefixes in the user's global instructions.

### Session 2: protocol foundation — `done`
- [x] `docs/protocol.md`: final encoding, framing, status/diagnostics, error codes, versioning.
- [x] `wire`/`protocol` C++ modules; request loop with stdout protection, fatal-error handler,
      `cl::opt` forwarding; malformed-frame handling; the `Info` request.
- [x] Python client (`tests/coop_client.py`) and harness (UBSan-report detection, crash reporting),
      wired into CTest.
- [x] Tests: `Info`; EOF handling; unknown kind; truncated/oversized/garbage bodies; many requests
      in one process. (Truncated *fields* need a kind with fields; session 3's tests add them.)

### Session 3: target queries — `done`
- [x] Move `ListTargets` and `DescribeTarget` (and `target_spec`) from the draft into
      `docs/protocol.md`; add their kinds to `RequestKind` and to `tests/coop_client.py`.
- [x] Target-spec resolution (triple normalization, default/`native` CPU, feature strings,
      `TargetMachine` creation, useful errors) as a shared helper.
- [x] `ListTargets` and `DescribeTarget`.
- [x] Tests: data layouts for several triples, CPU/feature lists, `native`, unknown triple/CPU;
      truncated requests and invalid option tags. (No request field is a `bool` or an enum yet;
      session 4's tests cover those.)

### Session 4: modules and `Optimize` — `done`
- [x] Module loading (bitcode/text), per-request context and diagnostic handler, linking
      (`link_only_needed`), triple/data-layout reconciliation, verification.
- [x] `Optimize`: textual pipelines, tuning options (minus vectorization; open question 9),
      `preserve`/internalize, bitcode or text output.
- [x] Tests: multi-module linking (including symbol conflicts), invalid bitcode, verifier failures,
      bad pipeline text, internalize + dead-code elimination, inlining at `O2`, text round trip;
      invalid `bool`s and enums in requests (the first such fields).

### Session 5: `Compile` — `done`
- [x] Codegen to object/assembly with reloc/code models, opt levels, function/data sections, and
      the optional integrated optimize step (`readOptimizeOptions` and `optimize` in
      `src/optimize.cpp`; `readModules`, `loadModules`, and `reconcileWithTarget` in
      `src/modules.cpp`). Without a triple in the spec or the module, `Compile` should fail with
      `invalid_target_spec`, as `Optimize` does for a spec without a triple.
- [x] Turn codegen error diagnostics (e.g., bad inline asm) into error responses.
- [x] Tests across x86_64, aarch64, riscv64, and wasm32: object formats, symbols in assembly,
      reloc-model effects, codegen errors; a crash (fatal error) is reported as a crash by the
      harness.
- [x] Replace `-coop-bench` (`src/bench.cpp`) with a script that benchmarks through the protocol
      (e.g., `scripts/bench.py`, timing `Compile` with `default<O2>` on
      `.llvm/bench/ScalarEvolution.bc`), and check it reproduces session 1's numbers.

### Session 6: CI, part 1 (LLVM builds and caching) — `done`
- [x] Workflow with the nine LLVM jobs, toolchain setup, cache restore/save, weekly cache warming
      (`.github/workflows/ci.yml`, `scripts/ci/`).
- [x] `actionlint` and `shellcheck` clean; the Linux steps rehearsed in an `ubuntu:24.04` container
      on aarch64 (session log).
- [x] User pushes and reports; iterate until all nine prefixes build and cache. Things to look
      at in the first run: whether apt.llvm.org serves x86_64 as it does aarch64, disk space on
      the x86_64 runner, and the macOS jobs (Apple clang building LLVM 23 with ThinLTO and UBSan
      has never run).

### Session 7: CI, part 2 (coop builds, tests, artifacts) — `done`
- [x] `coop` jobs: `release` and `hardened` links (ThinLTO; fully static musl + mimalloc on
      Linux) and split debug info per platform, checked by `scripts/ci/check-executable.sh`
      (Linux: fully static; macOS: only system libraries, valid signature, matching dSYM).
- [x] Run the test suite against the `test`, `release`, and `hardened` builds on all three
      platforms.
- [x] Package `coop`, `coop-hardened`, and their debug info per platform
      (`scripts/ci/package.sh`) and upload the archives as artifacts.
- [x] Fix the two tests that would fail on macOS (see the session log).
- [x] Run the Rhombus library's tests in every `coop` job too, in place of session 8's `rhombus`
      job (the user's request), with `install-racket.sh` extended to macOS.
- [x] User pushes and reports; iterate until all nine `coop` jobs pass.
      First to look at: the macOS split debug info (`dsymutil` with ThinLTO's kept objects, and
      `strip` keeping the ad-hoc signature), never run before; the x86_64 musl sysroot with coop;
      and both test suites on x86_64 and macOS hosts, where they have never run.
- [x] Follow-up: cache coop builds and run the Rhombus tests in jobs of their own against them, so
      that changes to the library alone don't rebuild coop; drop `LICENSE` from the archives.
- [x] Follow-up: embedded license notices (`coop -licenses`), the Rhombus library's packages with
      bundled executables, their CI tests, and draft releases from tags (`RELEASING.md`).
- [ ] User pushes and reports on both follow-ups; later, pushes a test tag to try the `release`
      job, then makes the first release and registers the packages.

### Session 8: Rhombus library — `done`
- [x] Packages, wire codec, `Process` class with lifecycle, locking, stderr draining, crash
      detection and restart, and protocol-version check.
- [x] One method per request kind with keyword arguments and decoded results.
- [x] `raco test` suite against a built `coop`; Scribble docs.
- [x] A CI job running the Rhombus tests (`rhombus`), rehearsed in an `ubuntu:24.04` container.
      (Replaced in session 7 by running them in the `coop` jobs; see session 7's checklist.)

### Session 9: hardening and polish — `done`
- [x] Fuzz the request decoder (libFuzzer, local only) and fix findings. Fuzz coop's decoding,
      not LLVM's bitcode reader, which is known not to be robust (session 4). (`coop-fuzz` covers
      all of request handling, with stand-ins for LLVM's IR parsers; its findings, all fixed, are
      in the session log.)
- [x] Stress tests: large modules, many requests per process, memory staying flat across requests.
- [x] README usage documentation; revisit this plan's backlog.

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
- Find out why `release` is ~12% slower than Fedora's `libLLVM` on the benchmark (session 1);
  consider PGO for the release LLVM builds, trained on a representative workload.
- More hosts (x86_64 macOS, Windows).
- Memory after large requests (session 9): mimalloc keeps freed memory for a while, so a musl
  `coop` that handled a 24 MiB module stays at ~230 MB resident (`MIMALLOC_PURGE_DELAY=0`: 134 MB;
  glibc's `test` build: 137 MB) until later requests reuse it. Bounded and not growing, so left
  alone; if clients keep many idle processes, call `mi_collect` after a large request, or set
  mimalloc's purge options at startup.
- More fuzzing: a structure-aware mutator (decode, mutate fields, re-encode) instead of byte
  mutations guided by a dictionary; fuzzing LLVM's pipeline-text parser through coop (a short
  unguided run against the system LLVM found nothing); triples beyond session 9's sweep of
  architecture × OS × object format (vendors, environments, versions, subarchitectures).
- `DescribeTarget`'s CPU list for RISC-V includes the other XLEN's CPUs and those only for
  tuning, which a target spec for that triple can't use (session 9); it could leave them out, or
  mark them.
- The Rhombus library's "not done" list: a pool of processes for parallel clients; a timeout
  per request (a pass that never finishes hangs a process today); optionally retrying a request
  that crashed `coop` on `coop-hardened`, to turn a crash into a message.

## Session log

- **2026-11-28 (session 0)**: Initialized the repo (MIT) and wrote this plan. LLVM 23.1.6 is the
  newest 23.x release, so the scripted builds pin it.
- **2026-11-28 (session 0, follow-up)**: Decided with the user that Linux `release` builds are
  fully static musl executables with mimalloc, rather than glibc builds with a version floor
  (glibc 2.39 would exclude Ubuntu 22.04, Debian 12, and RHEL 8/9). The glibc `test` build keeps
  the full UBSan runtime. Added a musl spike to session 1 and risk 6.
- **2026-11-28 (session 1)**: Build infrastructure, as described above. Measurements on this
  machine (Lima VM on Apple Silicon, 8 cores, 46 GB; clang/lld 23.1.5; LLVM 23.1.6, all targets):

  | | LLVM build | prefix (raw / zstd -3) | `coop` link (time / peak RSS) |
  |---|---|---|---|
  | `test` (glibc) | 9.5 min | 1.9 / 0.44 GB | 1 s (lld) / 2.6 GB |
  | `release` (musl, full LTO) | 6.5 min | 1.1 / 0.46 GB | 6:55 / **20.6 GB** |
  | `release`, LLVM at `-g0` | 6.2 min | 0.73 / 0.28 GB | 6:23 / 16.9 GB |
  | `release`, ThinLTO, 8 / 3 jobs | 6.2 min | 1.3 / 0.55 GB | 2:25 / 4.9 GB; 5:20 / 3.4 GB |

  Before `LLVM_INCLUDE_TOOLS=OFF`, the `release` LLVM build took 14.7 min and peaked at 19.4 GB
  (libLTO and two fuzzers were full-LTO links of all of LLVM).
  Binaries: `release` `coop` is 123.6 MB stripped (`.rodata` 63 MB, `.text` 54 MB) plus a 169 MB
  `coop.debug` (22 MB with LLVM at `-g0`); fully static, no `PT_INTERP`. ThinLTO's is 125.7 MB.
  `test`'s is 480 MB, unstripped.

  Speed, on `ScalarEvolution.cpp` from LLVM compiled to bitcode at `-O0` (without `optnone`),
  three `default<O2>` + aarch64 object-file runs per process (hyperfine, idle machine):

  | build | time | | build | time |
  |---|---|---|---|---|
  | `dev` (Fedora `-O2`, no assertions) | 8.1 s | | `release-glibc` | 30.4 s |
  | `-O2` + assertions, no LTO | 16.1 s | | `release` musl, no mimalloc | 32.3 s |
  | `-Os` + assertions, no LTO | 24.4 s | | `release` musl + mimalloc | **28.6 s** |
  | ... + trapping UBSan | 37.2 s | | `release` with ThinLTO | 31.7 s |

  (The `-O2`/`-Os` variants were one-off glibc builds of LLVM; `dev` is a different LLVM build,
  so its comparison is approximate.) For 300 runs of a tiny module (per-request overhead),
  musl + mimalloc took 1.78 s, glibc 1.87 s, plain musl 2.27 s, ThinLTO 1.98 s.
  Other findings: NVPTX can't emit object files (only assembly), which `Compile` must report
  sensibly (session 5). Open questions 7 and 8 are new; 1 and 2 have numbers now.
- **2026-11-28 (session 1, follow-up)**: Decided with the user: ThinLTO everywhere and `-O2`
  instead of `-Os` (open questions 7 and 8), and two release binaries: `coop` (`release`: no
  LLVM assertions, no UBSan) and `coop-hardened` (`hardened`: assertions and trapping UBSan), so
  clients choose speed or checking per process. Why assertions aren't subsumed by validating the
  input: ~5% of LLVM's ~32,000 `assert`s are in IR/Bitcode/AsmParser/Linker, where the verifier
  and bitcode reader cover most of what they guard; the rest check internal invariants of
  transforms, analyses, codegen, and targets, which valid IR can break. About 17% of an
  assertion build's profile is the legacy pass manager re-verifying preserved analyses after
  every codegen pass (`verifyPreservedAnalysis`). Measurements (musl, ThinLTO, `-O2`):

  | | LLVM build | `coop` link (idle) | stripped | benchmark (3 runs / 300 tiny) |
  |---|---|---|---|---|
  | `release` | 7.5 min | 1:32 / 3.8 GB | 118 MB | 9.1 s / 0.78 s |
  | `hardened` | ~7 min | 2:20 / 4.9 GB | 147 MB | 24.8 s / 1.56 s |
  | `dev` (Fedora's `libLLVM`) | | | | 8.1 s / 0.77 s |

  `release` is still ~12% slower than Fedora's `libLLVM` on the large benchmark, for reasons not
  yet investigated (Fedora's build flags differ; see the backlog).
- **2026-11-28 (session 2)**: Protocol foundation, as described above: `docs/protocol.md` is the
  spec; `coop` serves `Info` with stdout protection, a fatal-error handler (exit status 3 for
  fatal usage errors), `__ubsan_default_options` (status 4 for UBSan reports), and SIGPIPE
  ignored (status 2 when the client goes away); 26 end-to-end tests pass against `dev`, `test`,
  `release`, and `hardened`. Decisions: protocol version 1 stays until the first release (kinds
  2–5 are reserved, not yet implemented); error codes are 1-based (0 is never valid) with 255 for
  internal errors; frame buffers grow as bytes arrive and buffers over 16 MiB are freed after each
  request; the skeleton survives as `-coop-bench` until session 5.
- **2026-11-28 (session 2, follow-up)**: Because session 1's experiments left doubt about which
  script version made the local prefixes (`test` predated `LLVM_INCLUDE_TOOLS=OFF`; `release` and
  `hardened` predated the ThinLTO/`-O2` commit), rebuilt the musl sysroot and all three prefixes
  from scratch with the current scripts (sources re-extracted, ccache off) and deleted the
  experiment leftovers. Measurements (8 cores, aarch64; machine not idle, load 3–6):

  | | LLVM build | prefix (raw) | `coop` link (time / peak RSS) | stripped |
  |---|---|---|---|---|
  | `test` | 9.6 min | 1.4 GB | | |
  | `release` | 5.6 min | 0.76 GB | 1:41 / 3.8 GB | 118 MB |
  | `hardened` | 8.0 min | 1.3 GB | 2:23 / 5.1 GB | 147 MB |

  Benchmark (3 runs of the `ScalarEvolution.bc` workload, hyperfine): `release` 11.2 s,
  `hardened` 30.5 s, `dev` 10.1 s; the absolute times are inflated by the load, but the ratios to
  `dev` (1.10× and 3.01×) match session 1's (1.12× and 3.06×), so the old prefixes were
  equivalent. (ccache wraps `clang` on this machine, but in session 1 only 6% of compiler calls
  were cacheable, so its timings stand.)

- **2026-11-28 (session 3)**: Target queries: `ListTargets` (2) and `DescribeTarget` (3), with
  target specs specified in `docs/protocol.md` and resolved by `src/target.cpp`; 43 end-to-end
  tests pass against `dev`, `test`, `release`, and `hardened`, including a `DescribeTarget` (so a
  `TargetMachine`) for 42 architectures under UBSan and assertions. Decisions and findings:
  - `DescribeTarget` returns the normalized triple, target name, object format (coop's own enum),
    data layout, pointer size, endianness, the CPU the target settled on, the enabled features,
    and the target's CPU names and features (LLVM's tables give CPUs no descriptions, so `cpus`
    is names only). It fails with `unsupported` for a target without a code generator.
  - CPUs and features are validated against the target's `MCSubtargetInfo` tables before LLVM
    sees them, since LLVM only prints a warning and ignores unknown ones (and `help`/`+help`
    print help). Features must carry `+`/`-` (LLVM asserts otherwise); empty items are ignored,
    as LLVM does. `isCPUStringValid` is virtual, so AArch64's aliases work (`apple-m1` resolves
    to `apple-a14`, and `cpu` reports the latter).
  - `native` requires the triple's architecture to equal the process's: this VM's host CPU is
    `generic`, which nearly every target accepts, and host feature names like `aes` also exist on
    x86, so without the check `native` silently "worked" for x86_64 here. The host's features
    are filtered to the ones the target knows and come before the spec's.
  - An empty CPU isn't the same as `generic` on AArch64 (empty adds `+v8a`), and `native` with a
    `generic` host CPU passes `generic`; the spec says so rather than papering over it.
  - LLVM's registry has alias targets (`arm64`, `arm64_32`, `amdgcn`, `bpf`) that no triple
    resolves to; `ListTargets` lists them anyway, and its doc says to pick targets by triple.
    DirectX (`dxil`) is experimental and not in `all`, so the DXContainer object format is
    specified but untested.

- **2026-11-28 (session 4)**: Modules and `Optimize` (4), with modules specified in
  `docs/protocol.md` and handled by `src/modules.cpp`, `src/optimize.cpp`, and
  `src/diagnostics.cpp`; 85 end-to-end tests pass against `dev`, `test`, `release`, and
  `hardened`. Decisions and findings:
  - Every diagnostic, errors included, goes into the response; the context's handler respects
    LLVM's filters, so remarks appear only when coop's command line enables them
    (`-pass-remarks=...`). Failure messages repeat the first error diagnostic (e.g., the linker's
    "symbol multiply defined"). New error code 13, `optimization_failure`, for a pass that reports
    an error diagnostic (untested: no IR pass in a preset pipeline seems to report one).
  - Without a target spec, a module's triple picks the target (as a spec without a triple would);
    with neither a spec nor a triple, the pipeline runs without a `TargetMachine`. A spec without a
    triple for a module without one is `invalid_target_spec`. Unknown module triples are
    `unknown_target`.
  - Each input module is verified before linking; the output is verified after a nonempty
    pipeline. Modules get the identifier `module N` after parsing (the buffer itself has no name,
    so no made-up source file name ends up in the output); parse errors are reported as
    `module N:line:col: message`.
  - The vectorization tuning options were dropped (open question 9): `default<O*>` and the other
    preset pipelines overwrite them from the level. `inliner_threshold` below -1 is
    `malformed_request`, because LLVM asserts that thresholds aren't negative (the `test` build
    caught this; a release build would have run with a nonsensical threshold).
  - `preserve` warns about names the module doesn't define. Textual IR is copied into a
    null-terminated buffer for the parser; bitcode is read in place.
  - LLVM's bitcode reader isn't robust: of 400 randomly truncated or byte-flipped copies of a 2 KB
    module, 9 failed an assertion in the reader on the `test` build (the rest gave
    `invalid_module` or parsed). The spec says so; this is LLVM's problem, within the "trusted
    client" non-goal.

- **2026-11-28 (session 5)**: `Compile` (5), specified in `docs/protocol.md` and handled by
  `src/handlers/compile.cpp`, with target-machine setup shared with `Optimize` in
  `src/target.cpp`; `scripts/bench.py` replaced `-coop-bench`. 127 end-to-end tests pass against
  `dev`, `test`, `release`, and `hardened`. Decisions and findings:
  - `codegen_options`: output kind, codegen optimization level, relocation and code models (0
    means the default), and `option<bool>` function and data sections (data sections default to
    the triple's, which is on for Wasm and XCOFF). No float ABI, exception model, or emulated-TLS
    options yet (backlog): the triple, module flags, and function attributes cover them for now.
  - The `TargetMachine` follows LLVM's LTO for what a request leaves open: relocation model from
    the `"PIC Level"` flag, code model from `"Code Model"`, ABI from `"target-abi"`, and the
    large-data threshold; and clang/llc for `TargetOptions` that differ from the struct's
    defaults (`UseInitArray`, which musl needs; the triple's emulated-TLS, TLSDESC, and
    data-section defaults; verbose assembly). `Optimize` uses the same setup.
  - LLVM reports a fatal error (or asserts) for code models a target lacks, so `coop` checks
    them first and answers `unsupported` (as for ROPI/RWPI outside ARM and non-PIC on AIX). The
    rules come from each target's `TargetMachine.cpp` and from a sweep of 4,902 combinations
    (42 architectures plus 15 OS-specific triples, every relocation and code model, both output
    kinds) on the `test` build, which also found the assertions for i386 + large and 32-bit
    PowerPC ELF + medium/large. Afterwards, no combination crashed on `test` or `hardened`
    except for IR the target can't select regardless of the models (thread-locals on AArch64's
    large model, on NVPTX, and on z/OS with PIC; addrspace-0 globals on AMDGPU and R600).
  - Codegen error diagnostics become `codegen_failure` (inline-asm constraints, the integrated
    assembler's errors, e.g. "4 byte unchecked GOT load/store relocation is not supported in
    LP64"); `Cannot select` is a fatal error, so a crash, which the tests check. MC errors that
    precede code generation (NVPTX and XCore have no object writers) go into the response's
    diagnostics through a handler on the `MCContext` instead of to stderr. The codegen verifier
    is off: modules are verified on input and after a pipeline already.
  - The `hardened` build trapped (UBSan alignment check) in RISC-V's and PowerPC's
    DetectDeadLanes for a function without virtual registers: `new VRegInfo[0]`, for which
    clang assumes 16-byte alignment because `sizeof(VRegInfo)` is 16, got an 8-byte block from
    mimalloc, whose smallest blocks are 8 bytes. `test` (glibc) can't see this. `build-llvm.sh`
    now patches mimalloc's minimal block size to 16 bytes (as its memory-tagging builds have
    it), making every allocation 16-byte aligned as with glibc and musl; this cost nothing
    measurable. Rebuilt `.llvm/release` (4.8 min) and `.llvm/hardened` (7.0 min) with it.
  - Benchmark via the protocol (`scripts/bench.py`, which includes Python's startup;
    hyperfine, 5 runs, idle machine), three `Compile` requests of `ScalarEvolution.bc` with
    `default<O2>` to an AArch64 object, and 300 requests of a tiny module:

    | build | 3 × large | peak RSS | 300 × tiny |
    |---|---|---|---|
    | `dev` (Fedora's `libLLVM`) | 8.28 s | 446 MiB | 0.83 s |
    | `release` | 9.09 s | 469 MiB | 0.85 s |
    | `hardened` | 24.9 s | 500 MiB | 1.64 s |

    This reproduces session 1's numbers (8.1, 9.1, and 24.8 s; 0.77, 0.78, and 1.56 s for the
    tiny module, which the in-process benchmark measured without Python and the protocol).
    `coop` links took 1:37 (3.8 GB) for `release` and 2:09 (5.1 GB) for `hardened`.

- **2026-11-29 (session 6)**: CI, part 1: `.github/workflows/ci.yml` with the nine `llvm` jobs,
  whose steps live in `scripts/ci/install-toolchain.sh` (apt.llvm.org clang on Linux, pinned by
  major version as `CI_CLANG_MAJOR` in `versions.sh`; Ninja on macOS) and
  `scripts/ci/llvm-cache.sh` (cache keys and paths, shared with session 7's jobs); see [CI](#ci)
  for the design. Not yet run on GitHub: it needs the user to push. Decisions:
  - The Linux toolchain counts in cache keys by its major version only, so apt.llvm.org's patch
    releases don't rebuild six prefixes; Apple's clang counts by its full build number.
  - Musl prefixes are cached together with their sysroot, since Alpine's packages move within a
    branch and coop must be built against the sysroot LLVM was.
  - `llvm` jobs only look entries up (`lookup-only`), except in the weekly scheduled run, which
    downloads them all to count as accesses.
  - Runs on `main` aren't cancelled by newer ones (they'd lose LLVM builds about to be cached).
  - Actions: `actions/checkout@v7`, `actions/cache/{restore,save}@v6` (the latest majors).
  Rehearsal: the Linux job's scripts in an `ubuntu:24.04` podman container on this aarch64
  machine (8 cores), from a copy of the repo: apt.llvm.org's arm64 packages installed clang
  23.1.6, and all three prefixes built (`release` 6.7 min, `hardened` 10.0 min, `test` 11.8 min).
  Peak disk use is the source tree (2.6 GB) plus the build tree (`release` 2.4, `hardened` 3.5,
  `test` 3.8 GB) plus the prefix, under 8 GB, which fits hosted runners. Going on into session 7's
  territory, `coop` built against each prefix in the container (`release` ThinLTO link 2:00,
  `hardened` 2:56), all 127 tests passed on all three, and the two musl executables are fully
  static. Compressed cache entries (`zstd -3 --long=30` of the local prefixes): `test` 254 MB,
  `release` 317 MB, `hardened` 557 MB, sysroot 63 MB.
  First CI run (2026-11-29): the Linux jobs installed the toolchain on both architectures; the
  macOS jobs failed at once because `macos-15` (15.8, Xcode 16.4, Apple clang-1700.0.13.5) now has
  a BSD `sha256sum` without GNU's `--status`, so `build-llvm.sh` compares digests itself now
  (preferring `shasum`). That changes the cache keys, so the next run rebuilds the Linux prefixes
  too.
  Second CI run (2026-11-29, commit `845ec61`): all nine prefixes built and were cached, so
  session 6 is done. Job times (each building its prefix from scratch, in parallel):

  | | `ubuntu-24.04` (x86_64) | `ubuntu-24.04-arm` | `macos-15` |
  |---|---|---|---|
  | `test` | 39 min / 292 MB | 39 min / 289 MB | 75 min / 378 MB |
  | `release` | 38 min / 440 MB | 22 min / 434 MB | 51 min / 328 MB |
  | `hardened` | 48 min / 698 MB | 33 min / 692 MB | 68 min / 545 MB |

  (sizes are the compressed cache entries, the Linux `release` and `hardened` ones with their
  sysroot): 4.0 GB of the 10 GB budget in all. The runners had 80–102 GB (Linux) and ~40 GB
  (macOS) free after a build. Toolchains: apt.llvm.org's clang 23.1.6 on both Linux runners;
  Apple clang-1700.0.13.5 (Xcode 16.4) on `macos-15`. The `rhombus` job came after that commit,
  so it hasn't run yet.

- **2026-11-29 (session 8)**: Rhombus library: `rhombus/coop-lib` (collection `coop`) and
  `rhombus/coop` (tests, Scribble docs), summarized under [Rhombus library](#rhombus-library);
  124 `raco test` checks pass against `test`, `dev`, `release`, and `hardened` (3–4 s each).
  Decisions and findings:
  - Results are classes, and `optimize`/`compile` return `Optimized`/`Compiled` with the
    response's diagnostics; protocol enums are Rhombus `enum`s of symbols. Tri-state options use
    `#'default`; `optimize` omits the target spec when triple, CPU, and features are all empty,
    and `compile` includes the optimization step when any of its options is given.
  - Exceptions are `coop.Failure` (extends `Exn.Fail`) with subclasses `coop.ErrorResponse` and
    `coop.Crash`, rather than Pille's `Exn.Fail.X` convention, so prefixed uses stay short
    (`coop.Crash`, not `coop.Exn.Fail.Coop.Crash`).
  - The version check reads only `Info`'s frozen prefix, so it works against any future `coop`.
    The tests use `rhombus/coop/coop/tests/fake-coop.sh` for a wrong version, a malformed
    response, a crash with a known exit status and stderr, and a request that never gets an
    answer (cancelled by `kill()` from another thread).
  - A crash's message leaves out the frames of LLVM's stack traces: a 4 KiB tail of a
    `Cannot select` crash was all frames, without the `LLVM ERROR:` line.
  - CI: `rhombus` job (see [CI](#ci)). Utah's snapshot hosts refused connections during the
    session, which is one more reason for the release. Rehearsed in an `ubuntu:24.04` container
    on aarch64: toolchain and `llvm-23-dev` 20 s, `coop` (`dev`) build 5 s, Rhombus 1.1 install
    3 s, the Rhombus tests 11 s (all 120 pass on Racket 9.3 and Rhombus 1.1, as on this
    machine's development Racket 9.4.0.7); the Python suite passes against that `dev` build too.

- **2026-11-29 (session 7)**: CI, part 2: the nine `coop` jobs (see [CI](#ci)), with their
  steps in `scripts/ci/check-executable.sh` and `scripts/ci/package.sh`. Not yet run on GitHub.
  Decisions and findings:
  - The `coop` jobs run `test`, `release`, and `hardened` on all three platforms, and check and
    upload `release` and `hardened` only. They wait for every `llvm` job (a matrix can't depend
    on one cell of another) but run even if one failed, since each needs only its own prefix.
  - Archives: tar.xz (`actions/upload-artifact`'s zips drop the executable bit), executable and
    debug info separately (the debug info is about twice the size), uploaded unzipped
    so they aren't wrapped in a zip. Locally (aarch64 Linux): `coop` 23 MB and its debug info
    50 MB; `coop-hardened` 31 and 52 MB; packaging takes ~20 s each with `xz -T0` on 8 cores.
  - Two tests assumed Linux and wouldn't have passed on macOS: `test_native_needs_the_host_arch`
    compared architecture names, but Apple's process triple spells AArch64 `arm64`; and
    `test_native` expected `native`'s CPU to be `host_cpu` verbatim, but on Apple silicon the host
    CPU can be an alias (`apple-m1` for `apple-a14`), and `DescribeTarget` reports the CPU an
    alias stands for. The latter now compares with describing `host_cpu` by name, and the spec
    and the Rhombus docs say that aliases resolve for `native`, too.
  - Rehearsed here: `check-executable.sh` and `package.sh` on the local `release` and `hardened`
    builds (and the former rejects the dynamically linked `test` build), and all 127 tests on
    `dev`, `test`, `release`, and `hardened`. The macOS paths of both scripts are untested.
  - At the user's request, the `coop` jobs run the Rhombus library's tests too, against every
    build, and the `rhombus` job (and `install-toolchain.sh --llvm-dev`, which only it used) is
    gone. `install-racket.sh` takes the Apple silicon `.dmg` on macOS (its SHA-256 is the
    release page's and matched a download; the image holds a relocatable `Racket v9.3` folder).
    Rehearsed on this machine with the script's Racket 9.3 and Rhombus 1.1 (a copy of the repo and
    a scratch `PLTUSERHOME`): all 124 checks pass against `test`, `release`, and `hardened`, in
    8–11 s each, plus 3 s for the install.
  - First GitHub run (`af4ff1a`): all 18 jobs passed except `coop (test, macos-15)`, whose
    `test_ubsan` saw SIGABRT rather than exit status 4: the sanitizer runtime defaults
    `abort_on_error` to 1 on Apple platforms, so its `Die()` aborts instead of exiting with
    `exitcode`. `__ubsan_default_options` now sets `abort_on_error=0` (status 4 is what the Rhombus
    docs promise too); `UBSAN_OPTIONS=abort_on_error=1` reproduces the failure on Linux.
  Second GitHub run (`5de5779`): all 18 jobs passed, so session 7 is done.
- **2026-11-29 (session 7, follow-up)**: At the user's request, the archives hold only the
  executable or its debug info, without coop's `LICENSE` or a directory around them, and CI no
  longer rebuilds coop for changes that don't touch it: a passing build is cached
  (`scripts/ci/coop-cache.sh`) and reused, and the Rhombus tests moved into nine `rhombus` jobs
  that restore it (see [CI](#ci)). Decisions:
  - The handoff from `coop` to `rhombus` jobs is the cache, not artifacts, so a failure in coop's
    own tests (which keeps the build out of the cache) now also fails the matching `rhombus` job,
    rather than letting it run.
  - LLVM cache keys take the Linux toolchain from `CI_CLANG_MAJOR` instead of asking the installed
    clang (the keys are unchanged), so the `llvm` jobs install the toolchain only on a miss, and
    the `coop` jobs only when they build.
  - Scheduled runs rebuild and retest coop even when it's cached, since the key doesn't cover the
    runner image (e.g., its Python); they don't overwrite the cache entry.
  - `package.sh --existing` reports the archives of a restored build to the upload steps.
  - Proposals for releases and for vendoring `coop` in the Rhombus packages are open questions 5
    and 10.
  Rehearsed here: `package.sh` (both modes) on the local `release` build, `coop-cache.sh` for all
  three configs (the LLVM keys are the same as before), `actionlint`, and `shellcheck`; the
  workflow itself needs a push.
- **2026-11-29 (session 7, second follow-up)**: Releases, as the user asked after discussing the
  design: see [Releases](#releases) and `RELEASING.md`. Decisions and findings:
  - Every package in the catalog comes from the latest release's assets, `coop-lib` included:
    with `coop-lib` from git, a fresh install would combine `main`'s library with the last
    release's executable. Pinning releases in the catalog would need edits (by hand, or by CI
    with the user's credentials) at every release, since a catalog entry has one source.
  - coop's version became `0.1` (from `0.1.0`), because it is the packages' version and Racket
    rejects `0.1.0`; the Python test checks for a valid Racket version.
  - The license notices are embedded rather than shipped as files, so the archives hold only the
    executable, as the user wanted. LLVM's license exception covers code compiled into a
    program's object form, which isn't obviously how a tool linking LLVM's libraries uses LLVM,
    so the LLVM license itself is included too (correcting this plan's earlier claim), as are the
    notices of the third-party code in LLVM's Support library that coop links.
  - `-licenses` writes to the real stdout (unlike `-help` and `-version`, which LLVM prints to
    `outs()`, which stdout protection sends to stderr).
  - Rehearsed here, with the Rhombus 1.1 (Racket 9.3) and 1.0 (Racket 9.2) releases, two fake
    releases (0.1 requiring Racket 9.2, 0.2 requiring 9.3, built by `racket-packages.sh`), and a
    local server standing in for GitHub's `latest` redirect and for pkgs.racket-lang.org:
    1. 0.1 installs on both, with the matching executable package (and runs on Rhombus 1.0).
    2. After publishing 0.2, while the catalog still has 0.1's checksums: a fresh install fails
       with "unexpected checksum on package"; an update finds nothing.
    3. Once the catalog has 0.2's checksums: Racket 9.3 updates to 0.2 (library and executable);
       Racket 9.2's update is refused (it would need `base` 9.3; the message is "package
       installed in a different scope", about `base`) and leaves 0.1 installed; a fresh install
       on 9.2 fails.
    4. With a version exception for 9.2 pointing at 0.1: a fresh install on 9.2 gets 0.1
       (library, executable, and `coop-hardened`), an update there finds nothing, and 9.3 still
       gets 0.2.
    Also rehearsed: CI's `packages` steps in a clean copy of the repo against Rhombus 1.1 (all
    124 Rhombus checks pass against the bundled executables, and the missing-`coop-hardened`
    message appears without that package); all Python tests on `dev`, `test`, `release`, and
    `hardened` (`-licenses` lists musl and mimalloc only in the musl builds); the Rhombus tests in
    this machine's development Racket with the dev packages linked; `actionlint` and
    `shellcheck`. The `release` job needs a tag push to run.
- **2026-12-02 (versions)**: Versions and tags, after discussing with the user whether tying
  tags to the packages' versions makes sense. It does: the package system decides updates by
  checksum, so a package's version matters only to `#:version` lower bounds, and those keep a
  new `coop-lib` from being installed with old executables only if every release raises the
  version, which a required `v<version>` tag guarantees. What was too rigid was needing a
  version change for a test tag. Changes:
  - `check-version.sh` now enforces all of Racket's syntax (`version/utils`'s `valid-version?`,
    less the fourth part): it accepted `0.100` and `0.1.1000`, which `raco pkg` rejects in a
    dependency and treats as `0.0` in an installed package. The Python test's check matches.
  - A tag `v<version>-<suffix>` makes a draft prerelease of the same files; the catalog follows
    `releases/latest`, which skips prereleases, so their packages keep the plain version.
  - `scripts/set-version.sh <version>` sets the version in `CMakeLists.txt` and all three
    `info.rkt` files (their own versions and their bounds on other coop packages), portably
    (macOS's bash 3.2 and BSD sed), then runs `check-version.sh`.
  Checked here: `--valid` against `valid-version?` on edge cases, tag matching, a
  `set-version.sh` round trip (0.1 → 0.2.3 → 0.1, rejecting 0.2.0), `release.sh` with a stub
  `gh` (plain and prerelease tags, and a mismatched suffixed tag), the Python test on `test`,
  `shellcheck`, and `actionlint`. The `CMakeLists.txt` comment and the test change alter
  `coop-cache.sh`'s key, so the next CI run rebuilds coop (not LLVM).
- **2026-12-02 (catalog archive)**: At the user's request, every release also has
  `coop-catalog-<name>.tar` (`<name>` the tag without its `v`), which unpacks to a directory
  that is a catalog (`pkg/<package>`, sources relative to it) holding the 9 packages
  (`packages/<package>.zip` with `.CHECKSUM`s) and a `README.txt` with the install command, so
  one download is enough to try a release (before publishing it, or a prerelease).
  `scripts/ci/catalog-archive.sh` makes it from the downloaded packages; the catalog writing
  moved from `racket-packages.sh` into `scripts/ci/write-catalog.sh`, which both use. The
  `release` job now installs Racket, unpacks the archive elsewhere, and runs
  `test-racket-packages.sh` on it (x86_64 Linux only) before creating the draft; `release.sh`
  expects the archive (32 files) and lists it in the notes. A plain tar, since the zips inside
  are already compressed (~240 MB with six executables' packages). Rehearsed here: the archive
  from this machine's packages (plus copies standing in for the other platforms'), `release.sh`
  with a stub `gh`, and CI's package test on the unpacked archive, from a clean copy of the
  repository, in the Rhombus 1.1 release (installs, `check-bundled.rhm`, all 124 checks pass);
  `racket-packages.sh --catalog` still writes the same entries; `shellcheck` and `actionlint`.
- **2026-12-02 (checkout credentials)**: Every `actions/checkout` sets `persist-credentials:
  false`. By default it leaves the job's token on disk for later `git` commands, which nothing
  here uses; in the `release` job that token can write, and the catalog archive's test steps
  (installing Racket, running the library's tests) run before the draft is created. Now only the
  step that runs `gh` gets it (`GH_TOKEN`). `ci.yml` is one of `coop-cache.sh`'s inputs, so the
  next run rebuilds coop (not LLVM). Checked with `actionlint`.
- **2026-12-02 (session 9)**: Hardening and polish. Decisions and findings:
  - **Fuzzing.** `coop-fuzz` (the `fuzz` preset: `test` plus `COOP_FUZZ=ON`, ASan, libFuzzer;
    coverage instruments coop's sources only) feeds each input to `respond`, extracted from the
    request loop for it, and checks the response against the spec. To keep the fuzzer in coop's
    code rather than LLVM's IR parsers (the trusted-client non-goal), a `COOP_FUZZING` build
    takes a module only as one byte selecting one of 14 textual-IR stand-ins
    (`fuzz/stand-ins.cpp`: linking conflicts, module flags, Mach-O, wasm, an unverifiable module,
    bad inline asm, mismatched layouts, ...) and runs only an allowlist of pipelines; target
    specs, models, linking, optimization, and codegen are real. `fuzz/make-corpus.py` encodes
    ~1,160 seed requests with `tests/coop_client.py`, plus a dictionary whose words also come with
    a `u32` length in front. libFuzzer's `-fork` mode crashed inside libFuzzer
    (`secondsSinceProcessStartUp`) on its first run here, so the README uses `-jobs`/`-workers`.
    Rate: ~11k requests/s per worker, ~600 MB resident each.
  - **Findings, all fixed**, with tests and spec changes, following session 5's policy (coop
    rejects request-level inputs that LLVM would assert on or report a fatal error for; the
    next day's log entry narrowed it, and moved the checks for fatal errors into the fuzzer):
    - Round 1 (seconds, 7 crashes): `Os`/`Oz` anywhere in a pipeline (LLVM 23's
      `parseOptLevel` reports a fatal usage error; now `invalid_pipeline` with advice to use `O2`
      and `optsize`/`minsize`); ROPI/RWPI outside ARM/Thumb ELF; a module's `"target-abi"` from
      another target (ARM, MIPS, PowerPC, and RISC-V assert on ABI names they don't know; now
      per-target rules, plus RISC-V's ILP32E or RV32E with D); AMDGPU subarchitectures that don't
      exist or don't match the CPU (fatal errors); and SPIR-V and ARM triples that LLVM can't
      target. For the last, a sweep (`scratchpad/sweep_formats.py`, not kept) compiled every
      architecture with a `TargetMachine` × 9 OSes × 9 object formats in the environment, in
      fresh processes: 2,295 of 3,888 triples crashed, never with the OS's default format and in
      2,227 of 2,968 with another one. coop now allows a non-default format only where it worked
      (ELF for x86 and AArch64, Mach-O for ARM/Thumb and little-endian AArch64), plus rules for
      big-endian ARM on Windows/Darwin and PowerPC on Darwin and little-endian AIX: 0 crashes
      after. ARM architecture names that LLVM's ARM parser doesn't know are rejected too.
    - Round 2 (15 min, 7 workers, 7 crashes): `inliner_threshold`s above ~1.3 million overflow
      `int` arithmetic in LLVM's inline cost analysis (×11 for AMDGPU and NVPTX, then the 150%
      vector bonus); the protocol now caps it at 1,000,000 (`malformed_request`). And one crash
      that didn't reproduce alone: LLVM's SPIR-V subtarget writes to the global `-spirv-ext`
      option (adding Intel's extensions, or replacing it with AMD's), so one SPIR-V request
      changed later ones' output and could make them fail ("Unable to meet SPIR-V requirements").
      `respond` now resets such options to their command-line values (`src/options.cpp`).
    - Round 3 (15 min, ~6.6M requests per worker; 2 crashes): ARM-mode triples for
      Windows (`armv8-...-windows-msvc`). LLVM disables ARM mode on Windows, so a leaf function
      gets a `codegen_failure` but a prologue makes frame lowering report a fatal error ("No SEH
      Opcode for instruction STMDB_UPD"); the sweep had missed it with its leaf-only module.
      Now `unsupported` (clang spells these `thumbv7-...`). M-profile ARM-mode triples
      (`armv7m-none-eabi`) switch to Thumb themselves and work.
    - Round 4 (15 min, ~7.6M requests per worker; 1 crash): `+xqci` on riscv64 ("'xqci' is
      only supported for 'rv32'"). LLVM's RISC-V code generator reports fatal errors for a CPU
      and features that don't make a valid ISA for the triple, which turned out to be a class:
      of the 59 CPUs that `DescribeTarget` lists for RISC-V, 40 crashed `Compile` on riscv32 and
      22 on riscv64 (each the other XLEN's CPUs, plus 4 CPUs only for tuning, like `rocket`,
      which make neither). `resolveTarget` now checks the XLEN and parses the ISA with
      `RISCVISAInfo` the way the code generator does, so all three request kinds answer
      `invalid_target_spec`; the other 19 and 37 CPUs still compile.
    - Round 5 (15 min, 7 workers, on the build with all of the above): no findings in ~45M
      requests (5.6–7.2M per worker); coverage of coop's code leveled off at 1,575 edges, and
      the corpus holds ~1,850 inputs. The rounds kept finding target-spec combinations that
      crash LLVM's code generators, though, so longer runs and the backlog's fuzzing ideas are
      likely to find more.
  - **Stress tests** (`tests/test_stress.py`): 24 MiB frames both ways (above the 16 MiB that
    buffers keep), 3000 functions, 300 linked modules, 20,000 diagnostics, and 330 rounds of all
    request kinds (each round's results compared with the first's). Resident memory after 30
    warm-up rounds and after 300 more: `test` 89/89 MB, `release` 76/76, `hardened` 102/102,
    `dev` 61/61. After one 24 MiB round trip: 137, 230, 256, and 110 MB; mimalloc (the musl
    builds) purges lazily, so current RSS is noisy there (`MIMALLOC_PURGE_DELAY=0` gives 134 MB),
    and the large-frame test compares peak RSS instead, which steps up ~30 MB once in the second
    round (352 → 382 MB on `test`) and then stays flat through round 8. On `hardened`, 3000
    functions optimize in 0.27 s and compile in 0.76 s; the 24 MiB module, 0.59 and 0.28 s. The
    suite takes 3.4–8.7 s depending on the build.
  - **README**: getting coop (the release archives, `coop` vs. `coop-hardened`), the command
    line, the request kinds, what coop does and doesn't check, a Rhombus example (run here), and
    building. The backlog is revisited (remarks already exist; new items for memory after large
    requests, more fuzzing, and the library's open items), and a risk added for LLVM's own state
    across requests.
  - Another session working in this checkout committed this session's uncommitted files along
    with its own change ("Don't leave the job's token in CI's checkouts"); the commit was split
    back into its own change and this session's, and this session committed promptly after.
  - Tests: 144 Python tests and 124 Rhombus checks pass on `test`, `release`, and `hardened`
    (Python also on `dev`). Nothing here changes `llvm-cache.sh`'s inputs, so CI rebuilds coop
    but not LLVM.
- **2026-12-03 (checks policy)**: The user decided that coop checks requests only for what a
  release build of LLVM gets wrong quietly or with undefined behavior, and leaves what LLVM
  reliably reports as a fatal error to LLVM, while keeping every finding written down (see
  [Per-request processing](#per-request-processing)). Each of session 9's findings was
  classified by turning its check off in an experimental build (environment variables, not
  kept) and sending its requests to fresh `release` and `test` processes:

  | finding | `release` without coop's check | now |
  |---|---|---|
  | `Os`/`Oz` in a pipeline | fatal usage error | LLVM's |
  | AMDGPU subarchitecture unknown, or a CPU of another | fatal usage error | LLVM's |
  | RISC-V CPU and features not a valid ISA for the triple | fatal usage error in `Optimize` and `Compile`; `DescribeTarget` answers | LLVM's |
  | ILP32E (or RV32E) with D | fatal usage error | LLVM's |
  | RISC-V's CHERI ABIs; MIPS `n32`/`n64` on 32-bit MIPS | fatal usage error | LLVM's |
  | ARM mode, or big-endian ARM, on Windows | `codegen_failure` for leaf functions, fatal error with a prologue (big-endian: an assertion first in `test`) | LLVM's |
  | little-endian AIX | fatal error in `Compile` | LLVM's |
  | ROPI/RWPI for Mach-O and COFF | compiles (assertion in `test`) | coop's |
  | unknown `target-abi` on ARM, MIPS64, PowerPC, RISC-V | compiles for another ABI (assertion in `test`) | coop's |
  | ARM architecture names unknown to ARM's parser (`armq`) | compiles for no CPU and no features | coop's |
  | big-endian ARM on Darwin | compiles (assertion in `test`) | coop's |
  | PowerPC on Darwin | SIGSEGV for objects | coop's |
  | non-default object formats (2,955 triples of 4,752: 48 architecture names × 11 OSes × 9 formats) | 1,687 SIGSEGV or SIGBUS, 388 compile an object or assembly, 880 fatal errors or error responses | coop's, all of them (open question 11) |
  | `inliner_threshold` above 1,000,000 | signed overflow | coop's |
  | `-spirv-ext` changed by a request | later requests change | coop's |

  The checks that moved went to `fuzz/known-fatal-errors.cpp` (with LLVM's messages), which only
  `coop-fuzz` compiles; `default<Os>` and `default<Oz>` left the fuzzer's pipelines and corpus.
  `docs/protocol.md` has a new section listing the known fatal errors, and the tests that
  expected error responses for them now expect crashes with LLVM's messages (a new
  `assertKnownCrash` in `tests/harness.py`), so a change in LLVM's behavior shows up. The ARM
  architecture-name check stays for a reason other than its original one: the fuzzer's
  `armv1x86_64-pc-windows-msvc` is a fatal error, but on other OSes such names compile quietly.
  Tests: 146 Python tests pass on `test`, `release`, and `hardened`.
