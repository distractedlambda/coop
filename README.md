# COOP: Codegen Out Of Process

COOP packages the parts of [LLVM][1] that a compiler typically needs for code generation
(running optimization pipelines, compiling modules to object code, and querying targets) into
a single `coop` executable, meant to run as a long-lived subprocess of a compiler.

- Requests arrive on stdin and responses leave on stdout, one response per request, in a small
  bespoke binary format.
- The protocol is stateless: there are no handles to objects living inside `coop`, so any
  request can go to any `coop` process. Modules travel as LLVM bitcode.
- A `coop` process handles one request at a time; parallel clients start several processes.

This repository also contains a [Rhombus][2] library that manages `coop` processes and exposes
an RPC-style interface to them.

## Getting `coop`

Each [release][3] has two executables for x86-64 Linux, AArch64 Linux, and AArch64 macOS, as
`coop-<arch>-<os>.tar.xz` and `coop-hardened-<arch>-<os>.tar.xz` (their debug info is in the
`-debug` archives):

- `coop` is LLVM 23 built for speed (`-O2`, ThinLTO, no assertions).
- `coop-hardened` adds LLVM's assertions and trapping checks for undefined behavior. It's
  about three times slower, but it turns many of LLVM's bugs (and problems with its input that
  LLVM doesn't diagnose) into crashes with a message rather than miscompilations. Since the
  protocol is stateless, a client can switch to it at any time, e.g. to retry a request that
  crashed `coop`.

The Linux executables are fully static (musl), so they run on any distribution. Both include
all of LLVM's targets (but not the experimental ones). To build them yourself, see
[Building](#building).

## Using `coop`

```
coop [LLVM options]
coop -licenses
```

`coop` reads requests from stdin until EOF, and exits with status 0 then. Its command-line
options are LLVM's own (`coop -help` lists them; e.g., `-x86-asm-syntax=intel` or
`-pass-remarks=inline`), and they apply to every request a process handles; that's the only
state a process has. `coop -licenses` prints the licenses of everything in the executable.

Every message is a frame: a little-endian `u32` length and that many bytes. A request starts
with its kind:

| Kind | Request | Takes | Returns |
|---|---|---|---|
| 1 | `Info` | nothing | the protocol and LLVM versions, the host's triple, CPU, and features |
| 2 | `ListTargets` | nothing | every target LLVM has |
| 3 | `DescribeTarget` | a target spec (triple, CPU, features) | data layout, pointer size, endianness, CPUs, features, ... |
| 4 | `Optimize` | modules, an optional target spec, a pipeline (e.g., `default<O2>`) and options | the module, as bitcode or textual IR |
| 5 | `Compile` | modules, a target spec, optimization (optional), codegen options | an object file or assembly, and optionally the final module |

A response is a status, LLVM's diagnostics, and either the result or an error code and message.
Modules are bitcode (or textual IR, for convenience), and a request can carry several, which are
linked into the first. [`docs/protocol.md`](docs/protocol.md) specifies all of this, down to the
byte; [`tests/coop_client.py`](tests/coop_client.py) is a complete client in about 450 lines of
Python, written from that specification.

What `coop` checks: every request is decoded completely, with bounds checks, before anything is
done, and malformed requests get error responses; input modules and optimized ones go through
LLVM's verifier; and target specs, relocation and code models, ABIs, and thread-local variables
that a release build of LLVM would quietly get wrong or crash on with undefined behavior are
rejected up front. What it
doesn't: what LLVM reliably reports as a fatal error is left to LLVM (`docs/protocol.md` lists
the target specs, ABIs, and models known to be such); LLVM's bitcode reader isn't hardened against
corrupt input; and some IR (e.g., an operation the target can't select) crashes LLVM. A crash ends the process with a message on stderr; the protocol being
stateless, a client starts a new one and carries on. In short, `coop` trusts its client the way a
compiler trusts its own input.

### From Rhombus

The `coop-lib` package (collection `coop`) depends on the package holding `coop` for the current
platform, so installing it installs the executable too (and `coop-hardened` installs the
hardened one):

```
raco pkg install coop-lib
```

```rhombus
#lang rhombus
import:
  coop

def square_ir:
  "define i32 @square(i32 %x) {\n"
    ++ "  %y = mul i32 %x, %x\n"
    ++ "  ret i32 %y\n"
    ++ "}\n"

block:
  Closeable.let p = coop.Process()
  println(p.describe_target(~triple: "riscv64-unknown-linux-gnu").data_layout)
  // Optimize and compile in one request: an AArch64 ELF object file, as a byte string.
  let obj = p.compile(
    square_ir,
    ~triple: "aarch64-unknown-linux-gnu",
    ~pipeline: "default<O2>").output
  // Or assembly, as a string.
  print(p.compile(square_ir, ~triple: "x86_64-unknown-linux-gnu", ~output: #'assembly).output)
  // Error responses are exceptions.
  try:
    p.compile(square_ir, ~triple: "x86_64-unknown-linux-gnu", ~cpu: "bogus")
    ~catch e :: coop.ErrorResponse:
      println(e.code)  // invalid_target_spec
```

A `coop.Process` restarts its subprocess after a crash (reporting the crash as a `coop.Crash`
exception), and is safe to share between threads (requests take turns). The `coop` package's
Scribble documentation (`rhombus/coop/coop/scribblings/coop.scrbl`) is the library's reference.

## Building

Building needs clang, lld, and the LLVM binary utilities of version 23, CMake 3.25 or later,
Ninja, and Python 3.10 or later for the tests. There are four CMake presets, each paired with an
LLVM prefix:

| Preset | LLVM | What it's for |
|---|---|---|
| `dev` | any installed LLVM 23 (e.g., a distribution's) | quick iteration |
| `test` | `.llvm/test`: assertions, UBSan | running the tests |
| `release` | `.llvm/release`: ThinLTO; static musl and mimalloc on Linux | the `coop` release executable |
| `hardened` | `.llvm/hardened`: `release` plus assertions and trapping UBSan | `coop-hardened` |

`scripts/build-llvm.sh --config <preset>` builds the LLVM prefix of `test`, `release`, or
`hardened` from the pinned LLVM source release (6–10 minutes on 8 cores; the musl builds also
download an Alpine sysroot), and then:

```
cmake --preset release
cmake --build --preset release
ctest --test-dir build/release --output-on-failure
```

leaves `build/release/coop` (and `coop.debug`). The `test` preset's build is the one to test
changes with; [`docs/building.md`](docs/building.md) describes the builds, and
[`fuzz/README.md`](fuzz/README.md) the fuzzer.

## Status

COOP works, and its CI builds, tests, and packages every executable; it has no release yet, and
until its first one, the protocol may change. [`docs/`](docs) holds the design, the plans
([`docs/backlog.md`](docs/backlog.md)), and how releases are made
([`docs/releasing.md`](docs/releasing.md)).

## License

COOP is distributed under the MIT license; see [`LICENSE`](LICENSE). The `coop` executable also
contains LLVM and, on Linux, musl and mimalloc, among others; `coop -licenses` prints all of
their licenses (see [`licenses/`](licenses/README.md)).

[1]: https://llvm.org
[2]: https://rhombus-lang.org
[3]: https://github.com/distractedlambda/coop/releases
