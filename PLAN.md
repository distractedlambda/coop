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
- GitHub CI for x86_64 Linux, aarch64 Linux, and aarch64 macOS that builds `coop` statically
  linked with LLVM, with monolithic (full) LTO, LLVM assertions, `-Os`, UBSan in trap-only mode,
  and split debug info, and that runs the test suite. LLVM builds are cached.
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
LICENSE, README.md, PLAN.md, CLAUDE.md
CMakeLists.txt, CMakePresets.json   coop build; presets dev / test / release (see below)
cmake/                              CMake helpers (sanitizer/LTO/debug-info flags)
src/                                coop's C++ sources
docs/protocol.md                    authoritative wire-format spec
tests/                              end-to-end tests (Python, stdlib only) and .ll inputs
scripts/build-llvm.sh               builds an LLVM install prefix for a given config
scripts/llvm-version                pinned LLVM version and source tarball SHA-256
.github/workflows/                  CI
rhombus/coop-lib/                   Rhombus client library (Racket package, collection `coop`)
rhombus/coop/                       umbrella package: Rhombus tests and Scribble docs
```

## Architecture of `coop`

### Process setup

- `main` uses `llvm::InitLLVM`, initializes all targets (`InitializeAllTargetInfos`,
  `...TargetMCs`, `...AsmPrinters`, `...AsmParsers` for inline asm), and forwards its own
  command-line arguments to `llvm::cl::ParseCommandLineOptions`. That gives clients a stateless way
  to set LLVM's global `cl::opt`s for a whole process (e.g., `-x86-asm-syntax=intel`) without any
  per-request global state.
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
- **Target resolution** (shared by the target, optimize, and compile requests): a *target spec*
  of triple, CPU, and feature string. The triple defaults to the primary module's triple (or the
  host's for `DescribeTarget`); CPU `"native"` means the host CPU (and host features). From the
  spec, build a `TargetMachine`. If the module has no data layout, set the target's; if it has a
  different one, that's an error. If the spec's triple differs from the module's non-empty triple,
  that's an error too (draft; may become an override).
- The verifier runs on the linked input before any pass and on the output (cheap relative to
  optimization; avoids confusing crashes deep inside passes).

### Source structure (draft)

- `wire.{h,cpp}`: frame I/O and a bounds-checked reader/writer for the primitive encodings.
- `protocol.{h,cpp}`: request/response structs and their encode/decode.
- `modules.{h,cpp}`: loading, linking, verification, triple/data-layout reconciliation.
- `target.{h,cpp}`: target-spec resolution and `TargetMachine` construction.
- `diagnostics.{h,cpp}`: context diagnostic handler; error type carrying a code and diagnostics.
- `handlers/{info,targets,optimize,compile}.cpp`: one file per request kind.
- `main.cpp`: process setup and the request loop.
- LLVM builds with `-fno-rtti` and `coop` must match; use `llvm::Error`/`Expected` instead of
  exceptions (`-fno-exceptions`).

## Protocol (draft)

The authoritative spec will be `docs/protocol.md` (session 2). This is the starting point.

### Encoding

- All integers little-endian. Primitives: `u8`, `u32`, `i32`, `u64`; `bool` = `u8` 0/1.
- `bytes` = `u32` length + raw bytes; `string` = `bytes` holding UTF-8.
- `list<T>` = `u32` count + elements; `option<T>` = `u8` 0 (absent) or 1 followed by `T`.
- Enums are `u8`. Structs are their fields in order; no padding, no field tags.
- Every message is a *frame*: `u32` body length + body. Because the frame length is read first,
  a body that fails to decode yields an error response without desynchronizing the stream.
- `u32` lengths cap a frame at 4 GiB, which is plenty for bitcode; revisit if that proves wrong.

### Messages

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

### Request kinds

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
   `bytes module`.
   - `optimize_options` = `string pipeline` (new-PM textual pipeline, as for `opt -passes=`, e.g.
     `default<O3>`, `default<Oz>`, `lto<O2>`; empty means "no passes", which makes `Optimize` a
     link-and-verify request), `option<list<string>> preserve` (if present, internalize every
     defined global except these, before the pipeline), and pipeline tuning options (loop
     vectorization, SLP vectorization, loop unrolling, loop interleaving, merge functions,
     `option<i32>` inliner threshold).
   - `output_format` = bitcode or textual IR.
   - Without a target spec, the pipeline runs with the module's triple if it has one (so TTI is
     accurate), else with no `TargetMachine`.
5. **`Compile`** (`modules`, `target_spec`, `option<optimize_options>`, `codegen_options`) →
   `bytes output`.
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

There are three build configurations, each a CMake preset paired with an LLVM install prefix built
by `scripts/build-llvm.sh --config <name> --prefix <dir>`. The script downloads the pinned LLVM
source tarball (`llvm-project-<ver>.src.tar.xz` from the GitHub release; SHA-256 checked),
configures, builds, and installs libraries, headers, and CMake exports only. CI and local
development use the same script.

Pinned LLVM: **23.1.6** (latest 23.x at planning time). Any 23.1.x works for development.

| | `dev` | `test` | `release` |
|---|---|---|---|
| LLVM | any installed LLVM 23 (e.g., a distro's shared `libLLVM`) | built by script | built by script |
| LLVM assertions | whatever it has | on | on |
| UBSan | off | full, `-fno-sanitize-recover=all`, LLVM + coop | `-fsanitize-trap=undefined`, LLVM + coop |
| Optimization | `-O2 -g` coop | `-O2`, line tables for LLVM, `-g` coop | `-Os` |
| LTO | no | no | full (monolithic) LTO of LLVM + coop |
| Linking | dynamic is fine | static LLVM | static LLVM; on Linux, fully static against musl |
| libc (Linux) | host's | glibc | musl, with mimalloc as the allocator |
| Debug info | inline | inline | split into a separate file |

Notes:

- LLVM settings common to the scripted configs: `LLVM_TARGETS_TO_BUILD=all` (see open questions),
  `LLVM_ENABLE_PROJECTS=` (just LLVM), `LLVM_BUILD_TOOLS=OFF`, `LLVM_INCLUDE_{TESTS,EXAMPLES,
  BENCHMARKS,DOCS}=OFF`, `LLVM_OPTIMIZED_TABLEGEN=ON` (tablegen built separately, unsanitized and
  optimized: much faster), and `LLVM_ENABLE_{ZLIB,ZSTD,LIBXML2,TERMINFO,LIBEDIT,LIBPFM}=OFF` so the
  result has no surprise dynamic dependencies.
- `test` uses LLVM's `LLVM_USE_SANITIZER=Undefined`, which means `-fsanitize=undefined
  -fno-sanitize=vptr,function -fno-sanitize-recover=all` plus LLVM's UBSan ignore list. `vptr`
  can't work without RTTI anyway; `coop` uses exactly the same flags so the two halves agree.
  "Full UBSan" therefore means everything in `-fsanitize=undefined` except those two.
- `release` passes its sanitizer flags through `CMAKE_{C,CXX}_FLAGS` instead
  (`-fsanitize=undefined -fsanitize-trap=undefined`, same exclusions and ignore list), with
  `LLVM_ENABLE_LTO=Full` so the installed static archives contain bitcode; `coop`'s link is then
  one monolithic LTO link over all of LLVM. On Linux this needs `clang`, `lld`, `llvm-ar`, and
  `llvm-ranlib` of a version that can read LLVM 23 bitcode.
- Split debug info: on Linux, link with `-g`, then `llvm-objcopy --only-keep-debug` into
  `coop.debug`, strip, and `--add-gnu-debuglink` (or `-gsplit-dwarf` + `llvm-dwp`; decide in the
  CI session based on what works with full LTO). On macOS, link with `-Wl,-object_path_lto,<path>`
  so `dsymutil` can find the LTO object, produce `coop.dSYM`, then `strip -S`. LLVM itself gets
  `-gline-tables-only` in `release` to keep the LTO link's memory in check (see open questions).
- macOS builds set `MACOSX_DEPLOYMENT_TARGET` (default: 13.0) for both LLVM and coop.
- **Linux `release` is a fully static musl executable** (LLVM, libstdc++ or libc++, and libc all
  linked in), so it runs on any Linux distribution, glibc- or musl-based, with no libc version
  floor. Details:
  - Trap-only UBSan needs no sanitizer runtime, so musl's weak compiler-rt support doesn't matter
    here. The `test` config, which needs the UBSan runtime, stays on glibc.
  - musl's `malloc` is slow for allocation-heavy code like LLVM, so `coop` statically links
    mimalloc as the process allocator (overriding `malloc`/`free`/`operator new`). Measure
    with and without it to confirm it's worth it.
  - The full-LTO link needs a clang/`lld`/`llvm-ar` that read LLVM 23 bitcode. Preferred route:
    cross-compile from the regular Ubuntu runners with apt.llvm.org's clang 23 and a musl sysroot
    (an Alpine minirootfs with the C/C++ development packages); the alternative is building inside
    an Alpine container, if Alpine's packaged clang is new enough.
  - Set `LLVM_DEFAULT_TARGET_TRIPLE` to the `-linux-gnu` triple, so `Info` doesn't report a musl
    default triple to clients.
  - The test suite runs against the `release` binary too, which covers the musl/mimalloc build
    that the glibc `test` build doesn't.

## Testing

- End-to-end tests in Python 3 using only the standard library (`unittest`), so they run on every
  CI runner without installing anything. `tests/coop_client.py` is an *independent* implementation
  of the protocol, written from `docs/protocol.md`, which double-checks the spec against the C++.
- A fixture starts `coop` (path from the `COOP` environment variable, set by CTest), sends
  requests, and checks responses; it captures stderr and fails any test whose stderr contains a
  UBSan report (`runtime error:`), and it reports crashes with the stderr tail. `UBSAN_OPTIONS`
  turns on stack traces.
- Test modules live as `.ll` files under `tests/inputs/` (textual IR is accepted, so no `llvm-as`
  is needed), with a few checked-in `.bc` files to exercise the bitcode path.
- Compiled output is checked by object-file magic/format and by looking for expected symbols and
  instructions in assembly output, for several targets (x86_64, aarch64, riscv64, wasm32, at least).
- `ctest` runs the Python suite; CI runs it against both the `test` and the `release` builds.
- The Rhombus library has its own `raco test` suite that runs against a built `coop`.

## CI (draft)

- Runners: `ubuntu-24.04` (x86_64), `ubuntu-24.04-arm` (aarch64), `macos-15` (aarch64).
- Toolchains: on Linux, clang/lld/llvm-ar 23 from apt.llvm.org, plus a cached musl sysroot for
  `release`; on macOS, Xcode's clang and `ld` (or Homebrew `llvm@23` with
  `-Wl,-lto_library,...`, if Apple's toolchain causes trouble).
- Jobs: one LLVM job per (platform, config) for `test` and `release` (6 jobs), each of which
  restores its prefix from cache and only builds on a miss; then one `coop` job per (platform,
  config) that builds, runs the tests, and (for `release`) uploads `coop` plus its debug file as
  artifacts.
- Caching: `actions/cache/restore` + `actions/cache/save` (split, so a built LLVM is saved even if
  later steps fail), keyed on a hash of `scripts/build-llvm.sh`, `scripts/llvm-version`, the
  platform, the config, and the compiler version. A weekly scheduled run restores every cache entry
  to keep it from being evicted after 7 days without access. Prefixes stay small (no tools, line
  tables only) to fit the 10 GB per-repository cache budget. If eviction or size still bites,
  switch to storing prefixes as release assets or OCI artifacts on GHCR.
- Workflows are checked locally with `actionlint`. Claude can't push, so every CI change needs the
  user to push and report back; plan for a few round trips.

## Rhombus library (draft)

- Packages `rhombus/coop-lib` (implementation; collection `coop`) and `rhombus/coop` (tests,
  Scribble docs), following the layout of the Pille repo. Check the package catalog for name
  clashes before settling on `coop`.
- Spawns `coop` via `rhombus/subprocess`, under its own custodian. The executable comes from an
  explicit argument, else the `COOP` environment variable, else `PATH`.
- stderr is drained continuously by a thread into a bounded buffer (so a chatty `coop` can't block
  on a full pipe), and the tail is attached to crash exceptions.
- A lock serializes requests per process (one in flight at a time, as the protocol requires).
- Sketch:

  ```
  import coop

  def p = coop.Process()
  p.info()
  p.targets()
  p.describe_target(~triple: "aarch64-unknown-linux-gnu", ~cpu: "neoverse-v2")
  p.optimize([main_bc, runtime_bc], ~pipeline: "default<O2>", ~preserve: ["main"])
  p.compile([main_bc], ~triple: "x86_64-unknown-linux-gnu", ~reloc: #'pic, ~output: #'object)
  p.close()
  ```

- Errors: an exception carrying the error code, message, and diagnostics for error responses; a
  distinct crash exception (exit status, stderr tail) when the process dies. After a crash, the
  next request restarts the process transparently (the protocol is stateless, so nothing is
  lost); successful responses also return their warnings/remarks.
- Docs follow the user's Scribble prose style (see their global instructions); code follows their
  Rhombus style.

## Risks

1. **Monolithic LTO link of all of LLVM.** A full-LTO link of `coop` with all targets may need
   many GB of RAM and a long single-threaded link. Standard `macos-15` runners have about 7 GB of
   RAM and 3 cores; the Linux runners have more. Session 1 measures peak RSS and time locally.
   Mitigations, in order of preference: fewer targets; `-gline-tables-only` (or no debug info) for
   LLVM in `release`; larger runners (paid); as a last resort, ask the user about ThinLTO.
2. **CI LLVM build time.** Building LLVM with UBSan on 3–4 cores could take a few hours (the job
   limit is 6 h). `LLVM_OPTIMIZED_TABLEGEN`, no tools/tests, and caching keep this to cache misses.
3. **Cache budget/eviction** (see CI): six prefixes must fit in 10 GB; measure in session 1.
4. **UBSan findings in LLVM itself.** A full-UBSan LLVM may trip on LLVM bugs in code paths `coop`
   exercises. Handle with LLVM's ignore list plus a project-local one, documenting every entry.
5. **CI iteration latency**, since only the user can push.
6. **musl toolchain and performance.** Cross-compiling LLVM and `coop` against a musl sysroot with
   full LTO is less-trodden ground, and musl's allocator (and possibly other libc routines) may
   cost noticeable speed. Session 1 tries the toolchain and the allocator locally; if the
   toolchain fights back, building in an Alpine container is the fallback.

## Open questions

Defaults in bold are what sessions do until the user says otherwise.

1. Which targets go in the builds? **All of them** (LLVM's `all`), unless the LTO measurements in
   session 1 force a cut.
2. Debug info in `release`: **line tables for LLVM, full `-g` for coop's own code**, or full `-g`
   everywhere?
3. ~~Linux binary portability~~ (resolved 2026-11-28: Linux `release` builds are fully static
   musl executables; see [Builds](#builds)).
4. Is the GitHub repo public? Free `ubuntu-24.04-arm` runners and the larger free Linux runner
   sizes are for public repos. **Assume public.**
5. Should CI also publish releases (e.g., attach artifacts to tags)? **Not yet**; artifacts only.
6. Should CI run the Rhombus library's tests (installing a Racket snapshot and Rhombus)? **Yes, on
   x86_64 Linux only**, once the library exists.

## Roadmap

Each session should end with everything committed, building, and its tests passing.

### Session 0: repository and plan — `done`
- [x] MIT license, README, `.gitignore`.
- [x] This plan.

### Session 1: build infrastructure — `todo`
- [ ] Project `CLAUDE.md` (pointing at this plan; nothing machine-specific).
- [ ] `scripts/llvm-version` (23.1.6 + SHA-256) and `scripts/build-llvm.sh` for `test` and
      `release`, with the settings above, on Linux and macOS.
- [ ] `CMakeLists.txt` + `CMakePresets.json` (`dev`, `test`, `release`), applying matching
      sanitizer/LTO/debug-info flags and linking LLVM's components (core, bitreader/writer,
      irreader, linker, passes, ipo, target, mc, all targets' codegen/asmparser/desc/info).
- [ ] A skeleton `coop` that initializes all targets, builds a `default<O2>` pipeline and a
      `TargetMachine` emitting an object file, so the link pulls in roughly everything the real
      binary will; it reads stdin until EOF and exits.
- [ ] Build it in `dev` against the installed LLVM; build both LLVM configs locally (long; run in
      the background) and build `coop` in `test` and `release`.
- [ ] Measure and record: LLVM build times, prefix sizes (raw and zstd-compressed), the `release`
      LTO link's peak RSS (`/usr/bin/time -v`) and time, and `coop`'s size with and without debug
      info. Revisit risk 1 and open question 1 with these numbers.
- [ ] musl spike (this VM is aarch64 Linux): assemble a musl sysroot, build the `release` LLVM
      prefix and a fully static `coop` against it with full LTO, and confirm it runs. Compare a
      representative `Optimize`/`Compile` workload's time (the skeleton's pipeline is enough)
      between glibc, musl, and musl + mimalloc. Record the results and revisit risk 6.
- [ ] Record where the local prefixes live in the user's global (machine) instructions, not in
      the project.

### Session 2: protocol foundation — `todo`
- [ ] `docs/protocol.md`: final encoding, framing, status/diagnostics, error codes, versioning.
- [ ] `wire`/`protocol` C++ modules; request loop with stdout protection, fatal-error handler,
      `cl::opt` forwarding; malformed-frame handling; the `Info` request.
- [ ] Python client (`tests/coop_client.py`) and harness (UBSan-report detection, crash reporting),
      wired into CTest.
- [ ] Tests: `Info`; EOF handling; unknown kind; truncated/oversized/garbage bodies; many requests
      in one process.

### Session 3: target queries — `todo`
- [ ] Target-spec resolution (triple normalization, default/`native` CPU, feature strings,
      `TargetMachine` creation, useful errors) as a shared helper.
- [ ] `ListTargets` and `DescribeTarget`.
- [ ] Tests: data layouts for several triples, CPU/feature lists, `native`, unknown triple/CPU.

### Session 4: modules and `Optimize` — `todo`
- [ ] Module loading (bitcode/text), per-request context and diagnostic handler, linking
      (`link_only_needed`), triple/data-layout reconciliation, verification.
- [ ] `Optimize`: textual pipelines, tuning options, `preserve`/internalize, bitcode or text output.
- [ ] Tests: multi-module linking (including symbol conflicts), invalid bitcode, verifier failures,
      bad pipeline text, internalize + dead-code elimination, inlining at `O2`, text round trip.

### Session 5: `Compile` — `todo`
- [ ] Codegen to object/assembly with reloc/code models, opt levels, function/data sections, and
      the optional integrated optimize step.
- [ ] Turn codegen error diagnostics (e.g., bad inline asm) into error responses.
- [ ] Tests across x86_64, aarch64, riscv64, and wasm32: object formats, symbols in assembly,
      reloc-model effects, codegen errors; a crash (fatal error) is reported as a crash by the
      harness.

### Session 6: CI, part 1 (LLVM builds and caching) — `todo`
- [ ] Workflow with the six LLVM jobs, toolchain setup, cache restore/save, weekly cache warming.
- [ ] `actionlint` clean; user pushes and reports; iterate until all six prefixes build and cache.

### Session 7: CI, part 2 (coop builds, tests, artifacts) — `todo`
- [ ] `release` link with full LTO (fully static musl + mimalloc on Linux) and split debug info per
      platform; verify the Linux binaries have no dynamic dependencies at all and the macOS one
      only system libraries (`otool -L`).
- [ ] Run the test suite against `test` and `release` builds on all three platforms.
- [ ] Upload `coop` and its debug file per platform as artifacts.
- Sessions 6 and 7 may merge if CI goes smoothly.

### Session 8: Rhombus library — `todo`
(Can run in parallel with sessions 6–7 once session 5 has settled the protocol.)
- [ ] Packages, wire codec, `Process` class with lifecycle, locking, stderr draining, crash
      detection and restart, and protocol-version check.
- [ ] One method per request kind with keyword arguments and decoded results.
- [ ] `raco test` suite against a built `coop`; Scribble docs.
- [ ] (If open question 6 stays "yes") a CI job running the Rhombus tests.

### Session 9: hardening and polish — `todo`
- [ ] Fuzz the request decoder (libFuzzer, local only) and fix findings.
- [ ] Stress tests: large modules, many requests per process, memory staying flat across requests.
- [ ] README usage documentation; revisit this plan's backlog.

### Backlog (unscheduled ideas)
- Optimization remarks returned in responses; pass timing/statistics.
- Several outputs from one `Compile` (e.g., object + assembly).
- Parallel codegen by module splitting inside one request (conflicts with single-threading; probably
  better done by the client).
- Bitcode/IR utilities: disassemble bitcode to text, strip debug info.
- More hosts (x86_64 macOS, Windows).

## Session log

- **2026-11-28 (session 0)**: Initialized the repo (MIT) and wrote this plan. LLVM 23.1.6 is the
  newest 23.x release, so the scripted builds pin it.
- **2026-11-28 (session 0, follow-up)**: Decided with the user that Linux `release` builds are
  fully static musl executables with mimalloc, rather than glibc builds with a version floor
  (glibc 2.39 would exclude Ubuntu 22.04, Debian 12, and RHEL 8/9). The glibc `test` build keeps
  the full UBSan runtime. Added a musl spike to session 1 and risk 6.
