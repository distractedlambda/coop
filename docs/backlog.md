# Backlog

What's next, then unscheduled ideas. Remove an item once it's done (the docs describe what
exists), and add ideas as they come up.

## Next: the first release (waiting on the user)

- The user pushes and reports on CI since its last reported run: the cached coop builds and the
  `rhombus` jobs, license notices, the Racket packages and their `packages` jobs, draft releases
  with the catalog archive, checkout credentials, and the checks policy (also for relocation and
  code models); and the macOS builds cross-compiled on Linux, with their `macos` job (nothing
  cross-built has run on macOS yet).
- The user pushes a prerelease tag (`v<version>-test`) to try the `release` job.
- The first release, and registering the packages in the catalog (see
  [`releasing.md`](releasing.md)).

## Ideas

- Pass timing and statistics in responses. (Optimization remarks already come back as
  diagnostics when coop's command line enables them, e.g. `-pass-remarks=inline`; choosing them
  per request would be new.)
- Several outputs from one `Compile` (e.g., object and assembly).
- More `codegen_options` when a client needs them: float ABI, exception model, emulated TLS,
  split DWARF, stack-size sections, a `-mtune`-style tuning CPU. Until then, LLVM's defaults for
  the triple apply (plus module flags and function attributes, which cover much of this).
- Parallel codegen by splitting a module within one request (conflicts with single-threading;
  probably better done by the client).
- Bitcode and IR utilities: disassemble bitcode to text, strip debug info.
- Find out why `release` is ~12% slower than Fedora's `libLLVM` on the benchmark; consider PGO
  for the release LLVM builds, trained on a representative workload.
- More hosts (x86-64 macOS, Windows). For x86-64 macOS, the cross build mostly needs the
  architecture made a parameter of `cmake/macos-toolchain.cmake` and of the SDK's libc++ (Zig's
  `libSystem.tbd` covers x86-64 too), plus a `macos-15-intel` runner for its tests.
- Structured pipelines, if text proves too limiting. LLVM has no data-level pass registry besides
  the text grammar, and its presets (`default<O2>`, ...) overwrite the vectorization tuning
  options from the level, so the alternative would be a preset (kind, level, tuning options)
  built through the C++ API, plus text pipelines at extension points (as `opt -passes-ep-*`
  does) or after it.
- Memory after large requests (see [`building.md`](building.md#static-musl-on-linux)): if clients
  keep many idle processes, call `mi_collect` after a large request, or set mimalloc's purge
  options at startup.
- More fuzzing: a structure-aware mutator (decode, mutate fields, re-encode) instead of byte
  mutations guided by a dictionary; fuzzing LLVM's pipeline-text parser through coop (a short
  unguided run against the system LLVM found nothing); triples beyond the sweep of
  architecture × OS × object format (vendors, environments, versions, subarchitectures).
- UEFI target specs are broken for more than TLS: ARM and Thumb UEFI fail an assertion in `test`
  for any module (MCAsmInfo and the triple disagree on exception handling) and segfault in
  release builds when writing objects; `i386-unknown-uefi` segfaults writing objects; and
  `x86_64-unknown-uefi-elf` asserts that UEFI is COFF only (and segfaults in release builds).
  The object-format rule should reject these, after a sweep of UEFI triples with ordinary
  modules.
- A thread-local stand-in module for `coop-fuzz`, so it exercises `checkThreadLocals` (the
  targets without TLS would then need entries in `fuzz/known-fatal-errors.cpp`).
- `DescribeTarget`'s CPU list for RISC-V includes the other XLEN's CPUs and those only for
  tuning, which a target spec for that triple can't use; it could leave them out, or mark them.
- The Rhombus library: a pool of processes for parallel clients; a timeout per request (a pass
  that never finishes hangs a process today); optionally retrying a request that crashed `coop`
  on `coop-hardened`, to turn a crash into a message.
