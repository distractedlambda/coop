# Builds

Four build configurations, each a CMake preset (`CMakePresets.json`) paired with an LLVM install
prefix; `fuzz` is a fifth preset, `test` plus the fuzzer (see [`fuzz/README.md`](../fuzz/README.md)).
`scripts/build-llvm.sh --config <name>` builds a prefix (default `.llvm/<name>`, where the presets
look; `--prefix` and `-DCOOP_LLVM_PREFIX=` put it elsewhere): it downloads the pinned LLVM source
release (SHA-256 checked) and installs only libraries, headers, and CMake exports. CI and local
development use the same script. `--libc glibc` makes glibc variants of `release` and `hardened`
(`.llvm/<name>-glibc`) for comparisons; no preset uses them.

Pinned versions (LLVM 23.1.6, mimalloc, the Alpine sysroot, and CI's clang) live in
`scripts/versions.sh`. Any LLVM 23.1.x works for `dev`.

| | `dev` | `test` | `release` | `hardened` |
|---|---|---|---|---|
| Executable | `coop` | `coop` | `coop` | `coop-hardened` |
| LLVM | any installed LLVM 23 (e.g., a distribution's shared `libLLVM`) | built by script | built by script | built by script |
| LLVM assertions | whatever it has | on | off | on |
| UBSan | off | full, `-fno-sanitize-recover=all`, LLVM + coop | off | `-fsanitize-trap=undefined`, LLVM + coop |
| Optimization | `-O2 -g` coop | `-O2`, line tables for LLVM, `-g` coop | `-O2`, line tables for LLVM, `-g` coop | same as `release` |
| LTO | no | no | ThinLTO of LLVM + coop | same as `release` |
| Linking | dynamic is fine | static LLVM | static LLVM; on Linux, fully static against musl | same as `release` |
| libc (Linux) | host's | glibc | musl, with mimalloc as the allocator | same as `release` |
| Debug info | inline | inline | split into a separate file | same as `release` |

Releases ship both `coop` and `coop-hardened`; since the protocol is stateless, a client can
switch between them freely.

## LLVM settings

- Common to the scripted configs: `LLVM_TARGETS_TO_BUILD=all`; `LLVM_ENABLE_PROJECTS=` (just
  LLVM); `LLVM_INCLUDE_TOOLS=OFF` (`LLVM_BUILD_TOOLS=OFF` alone still builds libLTO,
  libRemarks, and fuzzers, three of which link all of LLVM, which more than doubled the LTO
  build's time); `LLVM_BUILD_UTILS=OFF`; `LLVM_INCLUDE_{TESTS,EXAMPLES,BENCHMARKS,DOCS}=OFF`;
  `LLVM_OPTIMIZED_TABLEGEN=ON` (tablegen built separately with the plain host compiler,
  unsanitized and optimized: much faster); and
  `LLVM_ENABLE_{ZLIB,ZSTD,LIBXML2,LIBEDIT,LIBPFM,CURL,HTTPLIB,FFI}=OFF`, so the result has no
  surprise dependencies. On Linux, LLVM links with lld, and `LLVM_DEFAULT_TARGET_TRIPLE` is
  `<arch>-unknown-linux-gnu`, for musl builds too.
- Every scripted config builds LLVM with `-O2 -DNDEBUG` (LLVM takes `NDEBUG` back out when
  assertions are on); coop's own code gets `-DNDEBUG` in `release` only.
- One UBSan ignore list, `cmake/ubsan-ignorelist.txt` (LLVM's own entries plus a section for
  coop's, each saying why it exists), goes to LLVM and coop in every sanitized build.
- `test` uses `LLVM_USE_SANITIZER=Undefined` with `LLVM_UBSAN_FLAGS` set to
  `-fsanitize=undefined -fno-sanitize=vptr,function -fno-sanitize-recover=all` plus the ignore
  list, and coop uses exactly the same flags (`COOP_SANITIZE=undefined`). `vptr` can't work
  without RTTI anyway. "Full UBSan" means everything in `-fsanitize=undefined` but those two.
- `hardened` passes its sanitizer flags through `CMAKE_{C,CXX}_FLAGS` instead
  (`-fsanitize=undefined -fsanitize-trap=undefined`, same exclusions and ignore list;
  `COOP_SANITIZE=undefined-trap` for coop).
- `release` and `hardened` use `LLVM_ENABLE_LTO=Thin`, so the installed archives hold bitcode,
  and coop links with `COOP_LTO=thin`. On Linux that needs clang, lld, `llvm-ar`, and
  `llvm-ranlib` that can read LLVM 23 bitcode.
- macOS builds set `MACOSX_DEPLOYMENT_TARGET` (default 13.0) for LLVM and coop alike.

## Why ThinLTO and `-O2`

The original plan was one release executable with full LTO, assertions, trapping UBSan, and
`-Os`. It was ~3.5× slower than an ordinary optimized LLVM (assertions ×2.0, `-Os` ×1.5,
trapping UBSan ×1.5; about 17% of an assertion build's profile is the legacy pass manager
re-verifying preserved analyses after every codegen pass), hence two executables, both at `-O2`.

Full LTO of all of LLVM peaks at 20.6 GB of RSS and takes ~7 minutes on 8 cores, more than
GitHub's standard runners have (16 GB on Linux, 7 GB on `macos-15`). Fewer LLVM components
wouldn't help: 83% of LLVM's bitcode is pulled in anyway, through `InitializeAll*` (every
target's codegen) and `PassBuilder`'s textual pipeline parser (every pass). ThinLTO needs ~5 GB
with 8 backend jobs and makes `coop` ~10–12% slower. CMake still supports `COOP_LTO=full` (with
a prefix built with `LLVM_ENABLE_LTO=Full`); bringing it back would take fewer targets, larger
paid runners, or a self-hosted one.

## Debug info

`COOP_SPLIT_DEBUG_INFO`: on Linux, link with `-g`, `llvm-objcopy --only-keep-debug` into
`coop.debug`, then `--strip-all --add-gnu-debuglink`. On macOS, link with
`-Wl,-object_path_lto,<dir>` so that `dsymutil` finds the LTO objects, make `coop.dSYM`, then
`strip -S`.

LLVM gets only line tables (`-gline-tables-only`) in `release` and `hardened`, and coop's own
code full `-g`. Full `-g` for LLVM would make `coop.debug` 169 MB instead of 22 MB (and adds 18%
to a full-LTO link's peak RSS); the stripped executable is the same either way.

## Static musl on Linux

The Linux `release` and `hardened` executables are fully static against musl (LLVM, the C++
library, and libc all linked in), so they run on any distribution with no libc version floor.

- Trap-only UBSan needs no sanitizer runtime, so musl's weak compiler-rt support doesn't matter;
  `test`, which needs the runtime, stays on glibc.
- musl's `malloc` is slow for LLVM, so coop links mimalloc as the process allocator
  (`COOP_MIMALLOC`, on by default for musl): `build-llvm.sh` builds it (not LTO, baseline ISA)
  into the prefix, and coop links its `lib/mimalloc.o` as an ordinary object, replacing musl's
  `malloc` and friends. musl with mimalloc is 13–27% faster than plain musl and 5–6% faster
  than glibc. `build-llvm.sh` patches mimalloc's smallest block size from 8 to 16 bytes, so
  every allocation is 16-byte aligned, as clang assumes of `operator new` (`hardened`'s UBSan
  trapped on `new T[0]` otherwise).
- Toolchain (`cmake/musl-toolchain.cmake`): the host's clang 23, lld, and `llvm-ar` with
  `--target=<arch>-alpine-linux-musl --sysroot=<sysroot>`. `scripts/make-musl-sysroot.sh` makes
  the sysroot (`.llvm/musl-sysroot`, on demand) from the pinned Alpine minirootfs plus
  `musl-dev`, `g++`, and `linux-headers`, installed by running the minirootfs's own `apk`
  through its musl dynamic loader (no container or root, but the host must have the same
  architecture). Alpine's own clang can't read LLVM 23 bitcode, so building inside an Alpine
  container is out. The toolchain file leaves `CMAKE_SYSTEM_NAME` unset, so LLVM builds its
  native tablegen with the plain host clang.
- `LLVM_DEFAULT_TARGET_TRIPLE` is the `-linux-gnu` triple, so `Info` doesn't report a musl
  default triple to clients; `LLVM_HOST_TRIPLE` (the process's triple) is the honest
  `<arch>-unknown-linux-musl`.
- After a large request, mimalloc keeps freed memory for a while: a `coop` that handled a
  24 MiB module stays at ~230 MB resident (134 MB with `MIMALLOC_PURGE_DELAY=0`, 137 MB for
  glibc's `test`) until later requests reuse it. That is bounded, so it is left alone.

## Benchmarks

`scripts/bench.py` times `Compile` requests through the protocol; run it under `hyperfine` to
compare builds. The usual input is `.llvm/bench/ScalarEvolution.bc`: LLVM's
`ScalarEvolution.cpp` compiled to bitcode at `-O0` without `optnone`. On an 8-core AArch64 Linux
VM (Apple silicon), with three `default<O2>` requests compiling it to an AArch64 object, and 300
requests of a tiny module (per-request overhead):

| build | 3 × large | peak RSS | 300 × tiny |
|---|---|---|---|
| `dev` (Fedora's `libLLVM`) | 8.28 s | 446 MiB | 0.83 s |
| `release` | 9.09 s | 469 MiB | 0.85 s |
| `hardened` | 24.9 s | 500 MiB | 1.64 s |

On the same machine, LLVM prefixes build in 5–10 minutes, and coop's ThinLTO links take ~1:40
and 3.8 GB (`release`) and ~2:15 and 5.1 GB (`hardened`). The stripped executables are 118 MB
and 147 MB (23 MB and 31 MB as `.tar.xz`).
