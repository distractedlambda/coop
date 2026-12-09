# Tests

## The Python suite (`tests/`)

- `unittest`, standard library only, so it runs on every CI runner without installing anything.
  `ctest --test-dir build/<preset>` runs it with `COOP` set to that preset's `coop`.
- `coop_client.py` is an independent implementation of the protocol, written from
  [`protocol.md`](protocol.md) rather than from the C++, so it double-checks the spec.
- `harness.py` starts `coop`, sends its stderr to a temporary file (which can't block it), and
  fails any test whose stderr has a UBSan report (`runtime error:`); crashes are reported with
  stderr's tail. `coop` defines `__ubsan_default_options` (stack traces, exit status 4, and
  `abort_on_error=0`, without which Apple's runtime aborts), so no `UBSAN_OPTIONS` is needed.
- The hidden `-coop-test-hook=<stdout|fatal-error|abort|ubsan>` makes `coop` misbehave at the
  start of every request, to test stdout protection and how each kind of crash is reported.
- Test modules are textual IR in the test files themselves, so no `llvm-as` is needed; bitcode
  is exercised by round trips through `Optimize`'s bitcode output rather than checked-in `.bc`
  files.
- Compiled output is checked by object-file format and by looking for expected symbols and
  instructions in assembly, for several targets (at least x86_64, aarch64, riscv64, wasm32).
- `test_stress.py`: frames larger than the 16 MiB that coop's buffers keep, in both directions;
  3000 functions, 300 linked modules, and 20000 diagnostics in one request; and 330 rounds of
  every request kind in one process, checking that every response matches the first round's and
  that resident memory doesn't grow after warming up (peak memory, on Linux, for the large
  requests, since mimalloc returns freed memory lazily). About 4 s on `release`, 9 s on `test`.
- The suite runs against `test`, `release`, and `hardened`: `release` covers musl and mimalloc,
  which the glibc `test` build doesn't. For macOS, CI runs it against the cross-built `release`
  and `hardened` only, in the `macos` job (see [`ci.md`](ci.md)), since a cross build can't run
  where it's built.

## The Rhombus suite (`rhombus/coop/coop/tests`)

`raco test` against the `coop` that `COOP` names (an absolute path, since `raco test` changes
directories), or `scripts/ci/test-rhombus.sh build/<preset>/coop`, which also installs the
library if needed. `fake-coop.sh` stands in for a misbehaving `coop` (wrong protocol version,
malformed response, a crash, no answer).

## Fuzzing

`coop-fuzz` (the `fuzz` preset) is local only; [`fuzz/README.md`](../fuzz/README.md) describes
it and has the commands. The latest rounds (4 minutes with 7 workers, ~17M requests, after each
change to the checks) found nothing; coverage of coop's code had leveled off at ~1,575 edges.
