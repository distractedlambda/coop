# Fuzzing coop

`coop-fuzz` is a [libFuzzer][1] target that runs coop's request handling in-process: each input
is a frame body (a request), which goes through the same `respond` function that `coop`'s
request loop calls, and the target checks that the response is well-formed as
[`docs/protocol.md`](../docs/protocol.md) describes it (a valid status, diagnostics, error code,
and result for the request's kind, and nothing left over) and that it isn't `internal_error`.
Crashes, failed assertions (LLVM's included), LLVM's fatal errors, ASan's and UBSan's reports, and
malformed responses are findings.

It exercises coop's own code (decoding, target specs, the checks of relocation and code models,
module reconciliation, the request handlers), not LLVM's bitcode reader and IR parser, which
aren't robust against arbitrary input (docs/protocol.md says so), nor arbitrary pass pipelines.
So `coop-fuzz` is built with `COOP_FUZZING`, under which (`src/fuzzing.h`):

- a module must be a single byte, which selects one of the textual-IR modules in
  [`stand-ins.cpp`](stand-ins.cpp) (anything else is `invalid_module`);
- a pipeline must be one of the few in the same file (valid ones and invalid ones), or it is
  `invalid_pipeline`.

Everything else is real: target specs are resolved, `TargetMachine`s are made, and modules are
linked, optimized, and compiled for whatever target the request names.

## Building and running

Fuzzing is local only (CI doesn't run it). The `fuzz` preset is the `test` preset (the LLVM prefix
with assertions and UBSan) plus `COOP_FUZZ=ON`, which adds the `coop-fuzz` target, built with
clang's `-fsanitize=fuzzer` and ASan:

```
cmake --preset fuzz && cmake --build --preset fuzz
fuzz/make-corpus.py build/fuzz/work
cd build/fuzz/work
../coop-fuzz -dict=coop.dict -fork=7 -max_total_time=3600 corpus
```

`make-corpus.py` encodes about 1,200 seed requests (every kind, many targets, CPUs, features,
models, the stand-in modules alone and linked, every allowed pipeline, and some malformed
requests) with the Python test client, and writes a dictionary of triples, CPU names, features,
and pipelines, each also with its `u32` length in front so that it can replace a whole string
field. libFuzzer writes each finding to `crash-<hash>` (or `timeout-`, `oom-`) in the working
directory; `../coop-fuzz crash-<hash>` reproduces one.

Only coop's own code is instrumented for coverage: LLVM's libraries come from the prefix as they
are, so the fuzzer can't steer by coverage inside LLVM (its assertions and UBSan checks still
apply there).

[1]: https://llvm.org/docs/LibFuzzer.html
