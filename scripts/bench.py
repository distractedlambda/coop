#!/usr/bin/env python3
"""Benchmarks a coop executable through its protocol: starts one coop process, sends it the same
Compile request several times (by default, `default<O2>` and an object file for the module's
triple), and prints how long each request took, the total, and the process's peak RSS.

The input is a module (bitcode or textual IR); the usual one is .llvm/bench/ScalarEvolution.bc,
which is LLVM's ScalarEvolution.cpp compiled to bitcode at -O0 (without optnone), and
docs/building.md has reference numbers for it. For comparing builds, run this under hyperfine, e.g.:

    hyperfine 'scripts/bench.py --coop build/release/coop' 'scripts/bench.py --coop build/dev/coop'

Standard library only, like the tests, whose protocol client it uses."""

import argparse
import os
import resource
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tests"))

from coop_client import Coop, CoopCrash, CoopError, OutputKind  # noqa: E402

REPO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--coop", default=os.environ.get("COOP"),
                        help="the coop executable (default: $COOP)")
    parser.add_argument("--input", default=os.path.join(REPO, ".llvm", "bench",
                                                        "ScalarEvolution.bc"),
                        help="the module to compile (default: %(default)s)")
    parser.add_argument("--runs", type=int, default=3,
                        help="requests to send to the one process (default: %(default)s)")
    parser.add_argument("--pipeline", default="default<O2>",
                        help="the optimization pipeline; empty for none (default: %(default)s)")
    parser.add_argument("--triple", help="the target triple (default: the module's)")
    parser.add_argument("--cpu", default="", help="the target CPU (default: the target's)")
    parser.add_argument("--assembly", action="store_true",
                        help="emit assembly instead of an object file")
    parser.add_argument("--quiet", action="store_true", help="print only the summary")
    parser.add_argument("coop_args", nargs="*", help="arguments for coop (after --)")
    args = parser.parse_args()
    if not args.coop:
        parser.error("no coop executable: pass --coop or set COOP")

    with open(args.input, "rb") as f:
        module = f.read()
    request = {
        "target": {"triple": args.triple, "cpu": args.cpu},
        "optimize": {"pipeline": args.pipeline},
        "output_kind": OutputKind.ASSEMBLY if args.assembly else OutputKind.OBJECT,
    }

    coop = Coop(args.coop, args.coop_args)
    try:
        start = time.perf_counter()
        for i in range(args.runs):
            before = time.perf_counter()
            response = coop.compile([module], **request)
            elapsed = time.perf_counter() - before
            if not args.quiet:
                print(f"request {i + 1}: {elapsed:.3f} s, output {len(response.result)} bytes, "
                      f"{len(response.diagnostics)} diagnostics", file=sys.stderr)
        total = time.perf_counter() - start
        status = coop.close()
    except (CoopError, CoopCrash) as e:
        print(f"bench.py: {e}", file=sys.stderr)
        return 1
    finally:
        coop.dispose()
    if status != 0:
        print(f"bench.py: coop exited with status {status}", file=sys.stderr)
        return 1

    # On Linux, ru_maxrss is in KiB; on macOS, in bytes.
    max_rss = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    max_rss_mib = max_rss / (1 << 20) if sys.platform == "darwin" else max_rss / 1024
    print(f"{args.runs} request(s) in {total:.3f} s ({total / args.runs:.3f} s each), "
          f"coop's peak RSS {max_rss_mib:.0f} MiB", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
