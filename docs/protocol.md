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
  them. Two of coop's own options are for development: `-coop-bench` (see `src/bench.cpp`) and
  the hidden `-coop-test-hook` (see the tests).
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
| 8 | `invalid_target_spec` | the CPU or the feature string is invalid for the target |
| 9 | `target_mismatch` | a module's triple or data layout conflicts with the target |
| 10 | `invalid_pipeline` | an optimization pipeline doesn't parse |
| 11 | `codegen_failure` | code generation failed |
| 12 | `unsupported` | the target can't do what was asked (e.g., NVPTX can't emit object files) |
| 255 | `internal_error` | a bug in `coop` |

Codes 4–6 and 9–11 belong to request kinds that don't exist yet; their exact use will be settled
as those kinds are implemented. The message is for humans, and its wording isn't part of the
protocol.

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
   matches to it. If there is none, the error is `unknown_target`.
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

## Request kinds

### 1: `Info`

Describes this `coop` process and the machine it runs on.

```
request = (no fields)
result  = u32          protocol_version       -- 1
          string       coop_version           -- e.g., "0.1.0"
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
alignments of types follows from it. The `cpu` is the spec's (or, for an alias, the CPU it stands
for), the host's for `native`, or, for an empty one, whatever name the target gives its default
(often `generic`, sometimes empty). `enabled_features` covers everything the CPU and the feature
string turned on, including features that only describe the triple (e.g., x86-64's `64bit-mode`)
or tune scheduling.

### Reserved kinds

Kinds 4 and 5 are reserved for `Optimize` and `Compile`, which later sessions of the plan add (see
`PLAN.md` for their drafts). Until then, they are unknown request kinds.
