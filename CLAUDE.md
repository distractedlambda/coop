# COOP

COOP ("Codegen Out Of Process") is a single `coop` executable, statically linking LLVM 23, that
compilers run as a subprocess for optimization, code generation, and target queries, speaking a
small binary protocol over stdin/stdout; plus a Rhombus client library.

**Read [`PLAN.md`](PLAN.md) at the start of every session**: it holds the design, the roadmap of
session-sized chunks, open questions (with the defaults to follow until answered), and a session
log. Update it at the end of a session (status, checklist, log entry with decisions and
measurements) and commit it with the work.

## Building

- Three CMake presets (`CMakePresets.json`), each paired with an LLVM install prefix:
  - `dev`: any installed LLVM 23 found the usual way (e.g., a distribution's `libLLVM`), no
    sanitizers. For quick iteration.
  - `test`: `.llvm/test`, built by `scripts/build-llvm.sh --config test` (UBSan with its runtime,
    LLVM assertions on).
  - `release`: `.llvm/release`, built by `scripts/build-llvm.sh --config release` (full LTO,
    trapping UBSan, `-Os`, split debug info). On Linux it is a fully static musl executable with
    mimalloc, built with the host's clang/lld against a sysroot from
    `scripts/make-musl-sysroot.sh` (`.llvm/musl-sysroot`, made on demand).
  - `release-glibc` (Linux only) is `release` against glibc, for comparisons.
- `cmake --preset <name> && cmake --build --preset <name>`; output lands in `build/<name>/`.
- Building an LLVM prefix takes on the order of an hour; run it in the background. Pinned versions
  of LLVM, mimalloc, and the Alpine sysroot live in `scripts/versions.sh`.
- Everything under `.llvm/` (downloads, sources, build trees, prefixes, sysroot) is generated and
  ignored by git. The prefixes can live elsewhere: pass `--prefix` to the script and
  `-DCOOP_LLVM_PREFIX=...` to CMake.
- `cmake/ubsan-ignorelist.txt` applies to LLVM and coop alike; every coop-specific entry must say
  why it exists.

## C++ conventions

- C++20, LLVM's naming and coding conventions, 100-column lines.
- No RTTI and no exceptions (to match LLVM); use `llvm::Error`/`llvm::Expected`.
- Use LLVM's C++ APIs; use the C API only for functionality that exists only there.
- coop is single-threaded and stateless across requests: no per-process state a client could
  observe, beyond LLVM's global `cl::opt`s set from coop's own command line.
