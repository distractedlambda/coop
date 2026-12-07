# The coop protocol

This is the authoritative description of how a client talks to a `coop` process. It describes
protocol **version 1**.

## Transport

- A client starts `coop` as a subprocess, writes requests to its stdin, and reads responses from
  its stdout. Each request gets exactly one response, and the client must read a request's whole
  response before sending the next request (there is no pipelining).
- stderr carries free-form text for humans: messages LLVM prints, crash reports, stack traces.
  It is never part of the protocol, but a client should drain it continuously (a `coop` blocked
  on a full stderr pipe stops answering) and keep its tail for reporting crashes.
- `coop` keeps nothing from one request to the next that a client could observe: any request can
  go to any `coop` process of the same version, and a client may restart a process at any time.
- `coop`'s command-line arguments go to LLVM's command-line option parser (`llvm::cl`), so a
  client can set LLVM's process-wide options, e.g. `-x86-asm-syntax=intel`; `coop -help` lists
  them. (Some of LLVM's code changes such options while it works, e.g., LLVM's SPIR-V backend
  changes `-spirv-ext` for some vendors; coop gives them back their values from its command line
  before each request.) coop has two options of its own: `-licenses` prints the licenses of coop
  and of the software it contains to stdout and exits (status 0); the hidden `-coop-test-hook` is
  for its tests.
- To shut `coop` down, close its stdin between requests: it exits with status 0.

### Exit statuses

| status | meaning |
|---|---|
| 0 | stdin reached EOF at a frame boundary |
| 1 | bad command line, or another failure at startup |
| 2 | the stream broke: EOF in the middle of a frame, or a read or write error (e.g., the client closed stdout) |
| 3 | LLVM reported a fatal *usage* error (`reportFatalUsageError`); stderr has an `LLVM ERROR:` line |
| 4 | UBSan reported undefined behavior (only in builds with the UBSan runtime, i.e. the `test` build) |
| other | a crash: a signal, from a failed assertion, a fatal internal error in LLVM (`report_fatal_error`, which aborts after printing `LLVM ERROR:` and a stack trace), a trapping UBSan check, a segfault, ... |

A client should treat any end of the response stream other than after `coop` was told to exit as
a crash of the request in flight, and report it together with the exit status and stderr's tail.

## Encoding

All integers are little-endian, with no alignment or padding anywhere.

| type | encoding |
|---|---|
| `u8`, `u32`, `u64` | unsigned integers of 1, 4, and 8 bytes |
| `i32` | a two's-complement signed integer of 4 bytes |
| `bool` | a `u8` that is 0 (false) or 1 (true); other values are malformed |
| `bytes` | a `u32` length, then that many bytes |
| `string` | `bytes`, holding text (see below) |
| `list<T>` | a `u32` count, then that many `T`s |
| `option<T>` | a `u8` tag: 0 (absent), or 1 followed by a `T`; other tags are malformed |
| enums | a `u8`; values without a meaning are malformed |
| structs | their fields in order, with no tags or lengths |

`coop` doesn't validate that strings it receives are UTF-8; it passes them to LLVM as they are.
The strings it sends are UTF-8 text in practice, but some (diagnostics, symbol names) can contain
arbitrary bytes taken from a module, so a client should decode them leniently.

## Frames

Every request and every response is a *frame*: a `u32` length, then a *body* of that many bytes.
`coop` reads a request's whole frame before decoding any of it, so a body that fails to decode
gets an error response without desynchronizing the stream. A length of 0 is valid (and its empty
body is a malformed request).

`coop` allocates memory for a body as its bytes arrive, so a garbage length doesn't make it
allocate gigabytes up front; it waits for the bytes, though, and exits with status 2 if stdin
ends first.

## Requests and responses

```
request  = u8 kind, <the kind's fields>
response = u8 status, list<diagnostic>, <payload>
  status 0 (ok):    payload = <the kind's result fields>
  status 1 (error): payload = u8 error_code, string message

diagnostic = u8 severity, string message
severity   = 0 error | 1 warning | 2 remark | 3 note
```

The request kinds are listed [below](#request-kinds). A request whose body has bytes left over
after its last field is malformed, just like one that ends too soon.

*Diagnostics* are the messages LLVM reported while carrying out the request, in the order it
reported them, such as warnings from the backend or the IR linker; error responses carry them
too. A diagnostic of severity `error` normally comes with an error response.

### Error codes

| code | name | meaning |
|---|---|---|
| 1 | `malformed_request` | the body doesn't decode as a request of its kind (too short, bytes left over, an invalid `bool`, tag, or enum) |
| 2 | `unknown_request_kind` | the kind byte names no request kind of this version |
| 3 | `response_too_large` | the response wouldn't fit in a frame (4 GiB) |
| 4 | `invalid_module` | a module isn't valid bitcode (or textual IR) |
| 5 | `link_failure` | linking a request's modules failed |
| 6 | `verification_failure` | the IR verifier rejected a module |
| 7 | `unknown_target` | no registered target matches the triple |
| 8 | `invalid_target_spec` | the target spec is invalid: a CPU or feature the target lacks, or no triple where one is needed |
| 9 | `target_mismatch` | a module's triple or data layout conflicts with the target |
| 10 | `invalid_pipeline` | an optimization pipeline doesn't parse |
| 11 | `codegen_failure` | code generation reported an error (e.g., invalid inline assembly) |
| 12 | `unsupported` | the target can't do what was asked (e.g., NVPTX can't emit object files, 32-bit x86 has no large code model) |
| 13 | `optimization_failure` | an optimization pass reported an error |
| 255 | `internal_error` | a bug in `coop` |

The message is for humans, and its wording isn't part of the protocol.

## Versioning

The client library and `coop` ship together, so the protocol makes no attempt at compatibility
between versions. Instead, a client sends `Info` first and refuses to go on if
`protocol_version` isn't the version it speaks. The version is incremented on every change to
the protocol after the first release; until then it stays at 1, and the protocol may change
freely.

So that this check always works, `Info` is frozen: its request will always be the single byte
`1`, and its response will always begin with `u8 status`, `list<diagnostic>`, and
`u32 protocol_version`.

## Common structures

### Target specs

Requests that need a target name it with a *target spec*:

```
target_spec = option<string> triple    -- absent: the request kind's default
              string         cpu       -- "": the target's default; "native": the host's
              string         features  -- e.g., "+avx2,-fma"
```

`coop` resolves a target spec as follows; each step's failure is an error response.

1. The triple, if present, is normalized the way LLVM normalizes triples (e.g., `x86_64-linux-gnu`
   becomes `x86_64-unknown-linux-gnu`) and picks the registered target that LLVM's target registry
   matches to it. If there is none, the error is `unknown_target`. A combination of
   architecture, operating system, and object format that LLVM 23 accepts but then crashes on,
   or quietly compiles something else for, is `unsupported`: an object format named in the
   triple's environment (e.g., `x86_64-pc-windows-elf`) must be the triple's default one, except
   that x86 and AArch64 can also have ELF, and ARM, Thumb, and little-endian AArch64 can also
   have Mach-O; and neither big-endian ARM and Thumb nor PowerPC can be for Darwin. (Some
   others are [fatal errors](#fatal-errors-that-coop-leaves-to-llvm).)
2. A nonempty `cpu` other than `native` must be one of the target's CPU names (as
   `DescribeTarget` lists them) or an alias the target accepts for one (e.g., AArch64 takes
   `apple-m1` for `apple-a14`), or the error is `invalid_target_spec`. An empty `cpu` leaves the
   choice to the target, which can mean more than the target's `generic` CPU (e.g., AArch64
   enables Armv8.0-A features for an empty CPU, but not for `generic`).
3. `native` means the host's CPU (`Info`'s `host_cpu`) together with the host's features
   (`Info`'s `host_features`, minus any the target doesn't know), which come before the spec's
   own `features`. It is `invalid_target_spec` unless the triple's architecture is exactly the
   architecture `coop` runs on (e.g., `native` doesn't work for `i386` on an `x86_64` host) and
   the host's CPU is one of the target's CPUs.
4. `features` is a comma-separated list of items (empty items are ignored), each `+` or `-`
   followed by the name of one of the target's features (as `DescribeTarget` lists them);
   anything else is `invalid_target_spec`. Later items override earlier ones, and enabling or
   disabling a feature also enables or disables the features it implies or that imply it, as
   LLVM's subtarget logic decides.
5. LLVM matches ARM's and Thumb's architectures by their prefixes, and quietly compiles one whose
   name it doesn't know for a subtarget without a CPU or any features; so an ARM or Thumb
   architecture that LLVM's ARM target parser doesn't know (e.g., `armq`; plain `arm`, `armeb`,
   `thumb`, and `thumbeb` are fine) is `invalid_target_spec`. (AMDGPU's are matched by prefix
   too, but LLVM reports the ones it doesn't know as [fatal
   errors](#fatal-errors-that-coop-leaves-to-llvm).)

Beyond that, LLVM's triples are lenient, and so is `coop`: a vendor, operating system, or
environment that LLVM doesn't recognize counts as unknown rather than as an error. The checks
above (and those of [target machines](#target-machines)) cover the combinations that a release
build of LLVM crashed on or quietly compiled when 48 architecture names were tried with 11
operating systems and every object format, but not necessarily every unusual triple that LLVM
accepts.

### Modules

Requests that take IR take one or more modules, which act as one:

```
modules = list<bytes> modules           -- bitcode or textual IR; the primary module first
          bool        link_only_needed
```

The list must have at least one module, or the request is `malformed_request`. Modules are
numbered from 1 in error messages. `coop` loads them as follows; each step's failure is an error
response.

1. Each module is parsed, as bitcode if it starts with bitcode's magic number and as textual IR
   otherwise (which is convenient for tests and debugging; bitcode is faster to read). A module
   that doesn't parse is `invalid_module`, and so is bitcode that LLVM 23 can't read (e.g., from
   a newer LLVM). Parsing upgrades IR from older LLVMs, and it drops debug info that's invalid,
   with a warning diagnostic. LLVM's bitcode reader isn't hardened against corrupt input, though:
   bitcode that was damaged (e.g., truncated or with bytes flipped) usually gets
   `invalid_module`, but can also crash `coop`, e.g. on a failed assertion.
2. Each module is checked by LLVM's IR verifier, and one it rejects is `verification_failure`.
3. Modules 2 to *n* are linked into the primary module, in order, by LLVM's IR linker. If
   `link_only_needed` is true, a later module contributes only the definitions needed to resolve
   references that are still undefined at that point (as for a library); otherwise it contributes
   all of its definitions. Conflicting definitions of a symbol and other failures are
   `link_failure`. The linked module keeps the primary module's triple and data layout; the
   linker reports a warning diagnostic for a later module whose triple or data layout differs.

The linked module is then reconciled with the request's target, if it has one: a module without
a triple gets the target's, and a module with a triple whose normalized form differs from the
target's (normalized) triple is `target_mismatch` (which is checked before the module's flags
are used to set up the target, below); likewise, a module without a data layout gets
the target's, and a module with a data layout that differs from the target's (in meaning, not
just in spelling) is `target_mismatch`.

### Target machines

`Optimize` and `Compile` carry out a request for a target with an LLVM `TargetMachine`, which
they set up from the resolved target spec, the linked module, and (for `Compile`) the request's
`codegen_options`, as follows.

- The *relocation model* is the request's if it chooses one. Otherwise, as in LLVM's LTO, a
  module with a `"PIC Level"` module flag gets the static model for level 0 and the PIC model
  for any other level, and a module without one gets the target's default (e.g., static for
  x86-64 Linux, PIC for x86-64 macOS).
- Likewise, the *code model* is the request's if it chooses one, else the module's
  (`"Code Model"` module flag), else the target's default.
- The *ABI* (e.g., RISC-V's `lp64d` or LoongArch's `lp64s`) comes from the module's
  `"target-abi"` module flag, as clang sets it, and so does the large-data threshold of x86-64's
  medium code model (`"Large Data Threshold"`).
- LLVM's other target options are what clang and llc use by default: constructors and
  destructors go in `.init_array`/`.fini_array` (not `.ctors`), and the triple decides whether
  thread-local storage is emulated (e.g., on OpenBSD and old Android) and whether TLS descriptors
  are used (e.g., on AArch64).

A relocation model, code model, or ABI that the target doesn't support is `unsupported`, whether
it came from the request or from the module, where LLVM would otherwise fail an assertion, crash,
or (without assertions) quietly compile for something else. Most of the relocation and code
models that a target lacks are [fatal errors](#fatal-errors-that-coop-leaves-to-llvm) instead,
which `coop` leaves to LLVM. In LLVM 23:

- the ROPI and RWPI relocation models (and both together) exist only for ARM and Thumb ELF
  (other targets ignore them, or crash);
- 32-bit x86 has no large code model, and 32-bit PowerPC ELF (but not AIX) has no medium or
  large one (code generation fails assertions for them, which a release build of LLVM skips);
- ARM's and Thumb's ABIs are those whose names start with `aapcs` or `apcs`; MIPS's start with
  `o32`, `n32`, or `n64` (and any name goes for an N32 triple, e.g.
  `mips64-unknown-linux-gnuabin32`); PowerPC's start with `elfv1` or `elfv2`; and RISC-V's are
  `ilp32`, `ilp32f`, `ilp32d`, `ilp32e`, `lp64`, `lp64f`, `lp64d`, and `lp64e`, and CHERI's
  `il32pc64`, `il32pc64f`, `il32pc64d`, `il32pc64e`, `l64pc128`, `l64pc128f`, `l64pc128d`, and
  `cheriot`. Other targets accept any ABI name (and ignore one they don't know, perhaps with a
  warning on stderr), and so does RISC-V for one of the other register width. Some of these
  ABIs are [fatal errors](#fatal-errors-that-coop-leaves-to-llvm) for some targets, though.

### Fatal errors that coop leaves to LLVM

`coop` checks requests for what a release build of LLVM would get wrong without saying so: what
it would quietly compile into something other than what was asked for, or crash on with
undefined behavior (which `coop-hardened`'s assertions and checks turn into a crash with a
message, but `coop`'s don't). A request that LLVM reliably reports as a fatal error, it leaves to
LLVM, so the request crashes `coop` (see [exit statuses](#exit-statuses)) with LLVM's message on
stderr; a client sees that as a crash rather than as an error response. These are the known
ones in LLVM 23 (with their messages), which fuzzing `coop` and sweeps of targets found:

- the optimization levels `Os` and `Oz` as a pass parameter anywhere in a pipeline (e.g.,
  `default<Oz>` or `loop-unroll<Os>`), which LLVM 23 no longer has: size optimization comes from
  the `optsize` and `minsize` function attributes instead (`The optimization level "Oz" is no
  longer supported. Use O2 in conjunction with the minsize attribute instead.`);
- an AMDGPU architecture that LLVM matched by its prefix but doesn't know (e.g., `amdgpu12.7`,
  where `amdgpu9` and `amdgcn` are fine), or a CPU of another AMDGPU subarchitecture than the
  triple's (e.g., `gfx1100` for `amdgpu9`), in every request kind (`unknown subarch amdgpu12.7`,
  `invalid cpu 'gfx1100' for subarch amdgpu9`);
- for RISC-V, a CPU and features that don't make a valid ISA for the triple, in `Optimize` and
  `Compile` (`DescribeTarget` describes them): ones that make another XLEN than the triple's (for
  `riscv64`, an RV32 CPU such as `sifive-e31`, or `-64bit`; for either, a CPU only for tuning,
  such as `rocket`, which makes neither), or extensions that LLVM's RISC-V ISA parser rejects
  together or for the XLEN (e.g., `+zcf` for `riscv64`) (`RV64 target requires an RV64 CPU`,
  `RV32 and RV64 can't be combined`, `'zcf' is only supported for 'rv32'`);
- for 32-bit RISC-V, the ILP32E ABI, which is also the only one for RV32E (the `e` feature),
  together with the D extension (`ILP32E cannot be used with the D ISA extension`);
- RISC-V's CHERI ABIs (`Don't know how to lower this ABI`), and MIPS's 64-bit ABIs, `n32` and
  `n64`, for 32-bit MIPS (`64-bit code requested on a subtarget that doesn't support it!`);
- in `Compile`, ARM rather than Thumb for Windows, which is Thumb only (clang spells such
  triples `thumbv7-pc-windows-msvc`): a function without a prologue is `codegen_failure` (`uses
  ARM instructions, but the target does not support ARM mode execution`), but one with a
  prologue is a fatal internal error (`No SEH Opcode for instruction STMDB_UPD`); and so is
  big-endian ARM or Thumb for Windows (`unsupported library call operation`, or a failed
  assertion first in `coop-hardened`);
- in `Compile`, little-endian PowerPC for AIX (`cannot create AIX PPC Assembly Printer for a
  little-endian target`);
- in `Optimize` and `Compile`, a relocation model other than PIC for AIX (`invalid relocation
  model, AIX only supports PIC`);
- in `Optimize` and `Compile`, a code model that the target lacks: tiny and kernel for every
  target, except that AArch64 has tiny (for ELF only) and x86 has kernel; medium for AArch64 and
  XCore; and large for 32-bit LoongArch (with the targets' own messages, e.g. `Target does not
  support the tiny CodeModel`, `Only small, tiny and large code models are allowed on AArch64`,
  `tiny code model is only supported on ELF`, `Large code model requires LA64`, and `Target
  only supports CodeModel Small or Large`);
- in `Compile`, models that a target lacks only for some code, which it reports as fatal errors
  when it compiles such code (and compiles other code correctly): the medium code model for AIX,
  for accesses through the TOC (`Medium code model is not supported on AIX.`); AArch64's large
  code model, for thread-local variables other than local-exec ones (`ELF TLS only supported in
  small memory model or in local exec TLS model`); x32's large code model, for calls among
  others; and the PIC relocation model, for jump tables on MSP430 (these last two with messages
  such as `Cannot select: ...`, some after a failed assertion in `coop-hardened`).

The check of object formats in [target specs](#target-specs) also rejects some combinations that
LLVM would report as fatal errors (e.g., COFF for an operating system other than Windows), since
the rule that keeps out the many that it crashes on or compiles quietly would otherwise be much
more complicated.

## Request kinds

### 1: `Info`

Describes this `coop` process and the machine it runs on.

```
request = (no fields)
result  = u32          protocol_version       -- 1
          string       coop_version           -- e.g., "0.1"
          string       llvm_version           -- e.g., "23.1.6"
          string       process_triple         -- the triple coop itself was built for
          string       default_target_triple  -- LLVM's default target triple
          string       host_cpu               -- LLVM's name for the host CPU, e.g., "neoverse-v2"
          list<string> host_features          -- "+name" or "-name" for each feature LLVM
                                                 detected, sorted by name
```

`process_triple` and `default_target_triple` can differ: e.g., a Linux `coop` built against musl
reports a `-musl` process triple but a `-gnu` default target triple. `host_features` can be empty
on hosts where LLVM can't detect features.

### 2: `ListTargets`

Lists the targets this `coop` has, sorted by name.

```
request = (no fields)
result  = list<target>
target  = string name               -- LLVM's name for the target, e.g., "x86-64", "aarch64"
          string description        -- e.g., "64-bit X86: EM64T and AMD64"
          bool   has_target_machine -- whether the target can generate code (all of LLVM's can)
```

A target's name is not a triple, nor necessarily an architecture name (`x86-64` versus
`x86_64`); a client picks targets with triples.

### 3: `DescribeTarget`

Describes a target as a target spec picks it.

```
request = target_spec                   -- the triple defaults to Info's default_target_triple
result  = string       triple           -- the normalized triple
          string       target_name      -- as ListTargets names it
          u8           object_format    -- see below
          string       data_layout      -- the target's data layout string for the triple
          u32          pointer_size     -- in bits, for address space 0
          bool         little_endian
          string       cpu              -- the CPU the target settled on (see below)
          list<string> enabled_features -- the names of the features that are on, sorted
          list<string> cpus             -- the names of all of the target's CPUs (not
                                           aliases), sorted
          list<feature> features        -- all of the target's features, sorted by name
feature = string name
          string description

object_format = 0 unknown | 1 COFF | 2 DXContainer | 3 ELF | 4 GOFF | 5 MachO | 6 SPIR-V
              | 7 Wasm | 8 XCOFF
```

The resolved target must have a code generator (`has_target_machine`), or the error is
`unsupported`. The `data_layout` depends only on the triple for nearly every target, and is what
a client puts in a module it generates for that triple; anything else about the sizes and
alignments of types follows from it. The `cpu` is the spec's, or the host's for `native` (in
either case, for an alias, the CPU it stands for: e.g., `apple-a14` for an `apple-m1` host), or,
for an empty one, whatever name the target gives its default (often `generic`, sometimes empty). `enabled_features` covers everything the CPU and the feature
string turned on, including features that only describe the triple (e.g., x86-64's `64bit-mode`)
or tune scheduling.

### 4: `Optimize`

Runs an optimization pipeline over a module and returns the result.

```
request = modules             modules
          option<target_spec> target         -- the triple defaults to the primary module's
          optimize_options    options
          u8                  output_format  -- 0 bitcode | 1 textual IR
result  = bytes               module         -- in the output format

optimize_options = string               pipeline
                   option<list<string>> preserve
                   option<bool>         loop_interleaving   -- default: true
                   option<bool>         loop_unrolling      -- default: true
                   option<bool>         merge_functions     -- default: false
                   option<i32>          inliner_threshold   -- default: -1
```

The modules are loaded as [above](#modules). The target is then chosen as follows:

- With a target spec, the target is the spec's, resolved with the primary module's triple as the
  default; if the spec has no triple and the module has none either, the error is
  `invalid_target_spec`.
- Without a target spec, if the module has a triple, the target is the one a spec with no triple,
  CPU, or features would give: the module's triple, the target's default CPU, and no extra
  features. (Functions' own `target-cpu` and `target-features` attributes apply as usual in either
  case.)
- Without a target spec and without a triple in the module, there is no target: the pipeline runs
  with LLVM's target-independent defaults (e.g., for cost models), and nothing is reconciled.

With a target, the module is reconciled with it as [above](#modules), and the pipeline runs with
that target's `TargetMachine`, set up as [above](#target-machines) with the default code
generation optimization level and no choices of its own, so that target-specific analyses and
passes are accurate.

The `options` say what to run:

- `pipeline` is a pipeline in the textual syntax of LLVM's new pass manager, as `opt -passes=`
  takes it: e.g., `default<O2>`, `lto<O3>`, or `function(instcombine),globaldce`. An empty
  pipeline runs no passes, which makes `Optimize` a request to load, link, reconcile, and verify
  modules (and to convert between bitcode and textual IR). A pipeline that doesn't parse is
  `invalid_pipeline`, but one with the optimization level `Os` or `Oz` as a pass parameter (e.g.,
  `default<Oz>`), which LLVM 23 no longer has, is a [fatal
  error](#fatal-errors-that-coop-leaves-to-llvm). `coop` doesn't restrict which passes a
  pipeline names: passes that print write to stderr, and the few that write files (e.g.,
  `dot-cfg`) write them to `coop`'s working directory.
- `preserve`, if present, internalizes the module before the pipeline runs: every function,
  global variable, alias, and ifunc that the module defines with external linkage becomes
  internal, except those named in the list (by their IR names). The pipeline can then delete what
  nothing uses any more (every `default<...>` pipeline can). As with LLVM's `internalize` pass,
  the members of `llvm.used`, LLVM's special globals (`llvm.global_ctors` and so on), and the
  members of a comdat that keeps an external member stay as they are. A name in the list that the
  module doesn't define gets a warning diagnostic.
- The rest are LLVM's pipeline tuning options, which `default<...>` and the other preset pipelines
  consult; an absent option has its default (LLVM's, listed above). `inliner_threshold`
  overrides the inliner's threshold, and -1 means the default for the pipeline's optimization
  level; it must be from -1 to 1,000,000, or the request is `malformed_request` (LLVM asserts
  that thresholds aren't negative, and its arithmetic overflows for much larger ones). LLVM's
  command-line options can change some defaults too (e.g., coop's command line can include
  `-enable-merge-functions`).
- Loop and SLP vectorization aren't options: LLVM's preset pipelines turn both on at `O2` and
  `O3` and off at `O0` and `O1` (as clang does). A pipeline can control them by naming its passes
  itself (e.g., `loop-vectorize<vectorize-forced-only>`, as in the expanded pipeline that
  `opt -passes='default<O3>' -print-pipeline-passes` prints), and LLVM's `-vectorize-loops=false`
  and `-vectorize-slp=false` turn them off for a whole process.

Optimization remarks are diagnostics of severity `remark`, but only those that coop's command line
enables, with LLVM's `-pass-remarks=<regex>`, `-pass-remarks-missed=<regex>`, and
`-pass-remarks-analysis=<regex>` options. If a pass reports an error diagnostic, the error is
`optimization_failure`. After the pipeline, the verifier checks the module again; if it rejects
it, the error is `verification_failure` (which means a bug in LLVM, or a pipeline that included
passes that only work in particular combinations).

The result is the module as bitcode, as LLVM 23 writes it, or as textual IR.

### 5: `Compile`

Compiles a module to an object file or to assembly, optionally running an optimization pipeline
over it first, and optionally returns the module as code generation left it.

```
request = modules                  modules
          target_spec              target        -- the triple defaults to the primary module's
          option<optimize_options> optimize      -- absent: no optimization pipeline
          codegen_options          codegen
          option<u8>               final_module  -- absent: don't return it; else its format:
                                                    0 bitcode | 1 textual IR
result  = bytes                    output        -- an object file or assembly text
          option<bytes>            final_module  -- present if the request asked for it

codegen_options = u8           output_kind        -- 0 object | 1 assembly
                  u8           opt_level          -- 0 none | 1 less | 2 default | 3 aggressive
                  u8           reloc_model        -- 0 default | 1 static | 2 pic
                                                     | 3 dynamic_no_pic | 4 ropi | 5 rwpi
                                                     | 6 ropi_rwpi
                  u8           code_model         -- 0 default | 1 tiny | 2 small | 3 kernel
                                                     | 4 medium | 5 large
                  option<bool> function_sections  -- default: false
                  option<bool> data_sections      -- default: the triple's (true for Wasm and
                                                     XCOFF, else false)
```

The modules are loaded as [above](#modules). The target is the spec's, resolved with the primary
module's triple as the default; if the spec has no triple and the module has none either, the
error is `invalid_target_spec`. The module is then reconciled with the target as
[above](#modules), and the `TargetMachine` is set up as [above](#target-machines), so a
relocation or code model of 0 (`default`) leaves the choice to the module or the target.

If `optimize` is present, its pipeline then runs exactly as for `Optimize` (including
`preserve`, which an empty pipeline still applies), with the same `TargetMachine` as code
generation; this saves sending the optimized module back and forth when a client wants both.

Then the target's code generator compiles the module (with LLVM's legacy pass manager, as llc
does):

- `output_kind` chooses an object file in the triple's object format (ELF, MachO, COFF, Wasm,
  ...) or assembly in the target's syntax, as LLVM prints it with comments (as clang's `-S`
  output has them). A target that can't emit the requested kind is `unsupported`; in LLVM 23,
  NVPTX and XCore emit only assembly (PTX, for NVPTX). LLVM's command-line options that change
  assembly apply, e.g., `-x86-asm-syntax=intel`.
- `opt_level` is the code generator's optimization level (as in llc's `-O0` to `-O3`); it's
  independent of the optimization pipeline's.
- `function_sections` and `data_sections` put every function and every global variable in a
  section of its own (e.g., `.text.name` and `.data.name` on ELF), so a linker can drop the unused
  ones.

If the request asks for the `final_module`, the result also carries the module as it was once
the code generator was done with it, as bitcode (as LLVM 23 writes it) or as textual IR, like
`Optimize`'s result. Code generation changes the IR before it selects instructions, so this is
neither the module the request sent nor the one its optimization step made: e.g., LLVM's IR
passes for code generation expand atomic operations the target lacks, lower intrinsics such as
`llvm.memcpy` and the stack protector, and move instructions closer to their uses
(CodeGenPrepare), all depending on `opt_level` and the target. `coop` doesn't verify it (it
has been valid IR in every case tried, and `coop` loads it again), but compiling it once more
needn't give the same output.

Thread-local variables in the module (after the optimization step, which may drop unused ones)
are `unsupported` where LLVM 23 would fail an assertion, crash, or quietly compile them as for
another object format or operating system: for UEFI with COFF (e.g., `x86_64-unknown-uefi`),
R600, and z/OS; for AMDGPU and SPIR-V with emulated TLS (e.g., for OpenBSD); and, unless TLS is
emulated, for ARM and Thumb Mach-O for an operating system other than Darwin and Windows (e.g.,
`thumbv7m-apple-macho`), and for AArch64 where Mach-O and Darwin don't go together (e.g.,
`aarch64-apple-macosx-elf`) or that is big-endian for Darwin. (Targets without any TLS, such as
NVPTX, AVR, and BPF, report fatal errors for them; see below.)

Errors that the code generator reports as error diagnostics, e.g. an inline-assembly operand that
no register satisfies or an instruction that the integrated assembler doesn't know, are
`codegen_failure`, and the diagnostics carry the details. But LLVM reports a few problems with the
module as fatal errors, which crash `coop` (see [exit statuses](#exit-statuses), and the [known
ones](#fatal-errors-that-coop-leaves-to-llvm) for target specs, ABIs, and models): most notably,
IR that the target's instruction selection can't handle (`LLVM ERROR: Cannot select: ...`), such
as another target's intrinsic or thread-local variables on GPU targets.
