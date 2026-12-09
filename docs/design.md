# How `coop` works

The design of the `coop` executable. The wire format is in [`protocol.md`](protocol.md), which
is authoritative wherever the two overlap; the builds are in [`building.md`](building.md).

## Goals and non-goals

- A long-lived subprocess for a compiler's code generation: optimizing modules, compiling them
  to objects or assembly, and describing targets. Nothing beyond that for now: no JIT, no linking
  of object files (lld).
- Single-threaded, with no pipelining: parallel clients run several processes.
- Stateless: every request is self-contained, with no handles or other per-process state a
  client could observe, beyond LLVM's global `cl::opt`s set from coop's own command line.
- No compatibility across protocol versions: the client library and `coop` ship together, and
  the client checks the version with `Info` at startup.
- The decoder must be robust (bounds-checked, no undefined behavior on bad input), but `coop`
  trusts its client the way a compiler trusts its own input; it doesn't defend against a hostile
  one.
- Hosts: x86-64 Linux, AArch64 Linux, and AArch64 macOS; not Windows or x86-64 macOS (yet).

## Process setup (`main.cpp`)

- `llvm::InitLLVM`, and every target's info, MC layer, asm printer, and asm parser (for inline
  assembly).
- The command line goes to `llvm::cl::ParseCommandLineOptions`, which gives clients a stateless
  way to set LLVM's global options for a whole process. Some of LLVM's code writes to `cl::opt`s
  itself (the SPIR-V subtarget changes `-spirv-ext` per vendor), so `options.cpp` records the
  command-line values of those options and `respond` restores them before each request.
- stdout protection: at startup, fd 1 is `dup`ed to a private descriptor used only for
  responses, and stderr is `dup2`ed onto fd 1, so whatever LLVM prints to stdout lands on stderr
  instead of corrupting the stream. Frames are read and written with plain `read`/`write` loops
  on the raw descriptors.
- Fatal errors (`report_fatal_error`, failed assertions, UBSan traps) aren't recoverable: the
  process dies with LLVM's message on stderr, and the client reports a crash and can start a new
  process. A custom fatal-error handler only makes sure a recognizable message reaches stderr.

## Each request

- A fresh `LLVMContext`, dropped at the end of the request, so nothing leaks between requests
  and memory is returned.
- A context diagnostic handler (`diagnostics.cpp`) collects warnings, remarks, and notes into
  the response (respecting LLVM's remark filters) and turns `DS_Error` diagnostics (e.g.,
  inline-assembly errors) into error responses instead of LLVM's `exit(1)`.
- Modules are parsed with `llvm::parseIR`, so textual IR works too (for tests and debugging),
  verified one by one (so errors name the module), and linked into the first in order
  (`Linker::LinkOnlyNeeded` on request). The output of the optimization pipeline is verified
  again, which is cheap next to optimizing and avoids confusing crashes deep inside passes.
- Target resolution builds a `TargetMachine` from a target spec and reconciles it with the
  module's triple and data layout; `protocol.md` ("Target specs", "Modules", "Target machines")
  says exactly how.

## What coop checks itself

The user's decision: coop checks only for what a release build of LLVM would get wrong
quietly (ignore, or compile something other than what was asked for) or with undefined behavior
(a segfault, or an assertion that only builds with assertions check). Whatever LLVM reliably
reports as a fatal error stays LLVM's to report, even though it crashes the process.

- Every finding is written down either way: checked ones where `protocol.md` specifies the
  check, the others under "Fatal errors that coop leaves to LLVM".
- `coop-fuzz` keeps the known fatal errors away from LLVM so it can find new things
  (`fuzz/known-fatal-errors.cpp`); a new reliable fatal error goes there, not into coop.
- One exception: the object-format rule for triples also rejects ~880 combinations that are
  fatal errors, because telling them apart from the ~2,000 that crash or compile quietly would
  take a much more complicated rule.
- Findings come from sweeps (every pair of models, or thread-local variables of every TLS model,
  on every triple coop accepts, compiling a handful of modules to objects and assembly) run
  against `test` and a release build of LLVM (`dev` with Fedora's `libLLVM` stands in), and from
  fuzzing.

## Source structure (`src/`)

- `wire.{h,cpp}`: frame I/O and a bounds-checked reader and writer for the primitive encodings.
  The reader's failures are sticky (later reads return zeros), so a handler decodes a whole
  request and checks once.
- `protocol.{h,cpp}`: constants (kinds, error codes, severities, exit statuses), `RequestError`
  (an `llvm::ErrorInfo` with an error code), and the handler interface (`RequestContext`: the
  request's reader, a writer for the result, the diagnostics).
- `server.{h,cpp}`: the request loop, dispatch by kind, response assembly (`respond`, which the
  fuzzer calls too), and the hidden `-coop-test-hook`.
- `options.{h,cpp}`: the `cl::opt`s that LLVM changes while working, restored before each
  request.
- `fuzzing.h`: what a `COOP_FUZZING` build (only `coop-fuzz`) substitutes for LLVM's IR parsers
  and pipeline parser (see [`fuzz/README.md`](../fuzz/README.md)).
- `modules.{h,cpp}`: decoding `modules`; loading, linking, verification, and triple and
  data-layout reconciliation; writing a module as bitcode or textual IR.
- `optimize.{h,cpp}`: decoding `optimize_options`, internalizing, and running a pipeline, for
  both `Optimize` and `Compile`.
- `target.{h,cpp}`: target specs and `TargetMachine`s, with the module-flag defaults and the
  checks of relocation and code models; and the check of thread-local variables before code
  generation.
- `diagnostics.{h,cpp}`: the context diagnostic handler.
- `handlers/{info,targets,optimize,compile}.cpp`: one file per request kind.
- `main.cpp`: process setup (above), plus SIGPIPE.

## Known risk: LLVM's own state

Statelessness rests on LLVM keeping nothing between requests beyond the `LLVMContext` and
`TargetMachine` that coop drops. Fuzzing found one exception (`-spirv-ext`, above); others
would show up as fuzzer findings that don't reproduce alone, or as results that change across
the rounds of `tests/test_stress.py`, which compares every response with the first round's.
