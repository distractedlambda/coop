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

## Status
Under construction; see [`PLAN.md`](PLAN.md) for the design and the roadmap, and
[`RELEASING.md`](RELEASING.md) for how releases are made.

## License
COOP is distributed under the MIT license; see [`LICENSE`](LICENSE). The `coop` executable also
contains LLVM and, on Linux, musl and mimalloc, among others; `coop -licenses` prints all of
their licenses (see [`licenses/`](licenses/README.md)).

[1]: https://llvm.org
[2]: https://rhombus-lang.org
