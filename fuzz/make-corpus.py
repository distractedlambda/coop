#!/usr/bin/env python3
"""Writes a seed corpus and a dictionary for coop-fuzz (see fuzz/README.md):

    fuzz/make-corpus.py <directory>

makes <directory>/corpus/ (one request body per file, encoded with tests/coop_client.py) and
<directory>/coop.dict. Modules are the fuzzer build's stand-ins (fuzz/stand-ins.cpp), named by
number, and pipelines are from its allowed set."""

import itertools
import os
import pathlib
import struct
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "tests"))

from coop_client import (  # noqa: E402
    CodeModel, Encoder, OptLevel, OutputFormat, OutputKind, RelocModel, RequestKind,
    compile_body, encode_target_spec, optimize_body)

# Numbers of the stand-in modules (fuzz/stand-ins.cpp).
PLAIN, CONFLICTING, USES_F, X86_PIC, AARCH64_LARGE, RISCV_ABI, WASM, UNVERIFIABLE, BAD_ASM, \
    LAYOUT_ONLY, MISMATCHED, MERGEABLE, MACHO_DATA, UNKNOWN_TRIPLE = range(14)
NUM_MODULES = 14

PIPELINES = [
    "", "default<O0>", "default<O1>", "default<O2>", "default<O3>",
    "lto<O2>", "thinlto-pre-link<O2>", "instcombine", "function(sroa,instcombine)", "globaldce",
    "inline", "verify", "bogus", "default<O9>", "function(", "loop(instcombine)",
]

TRIPLES = [
    None, "", "x86_64-unknown-linux-gnu", "x86_64-pc-windows-msvc", "x86_64-apple-macosx",
    "i686-unknown-linux-gnu", "aarch64-unknown-linux-gnu", "arm64-apple-macosx",
    "armv7-unknown-linux-gnueabihf", "thumbv7m-none-eabi", "riscv64-unknown-linux-gnu",
    "riscv32-unknown-elf", "wasm32-unknown-unknown", "wasm64-unknown-unknown",
    "powerpc64le-unknown-linux-gnu", "powerpc-ibm-aix", "s390x-ibm-linux", "mips-unknown-linux-gnu",
    "loongarch64-unknown-linux-gnu", "nvptx64-nvidia-cuda", "amdgcn-amd-amdhsa",
    "spirv64-unknown-unknown", "bpfel", "avr", "msp430", "xcore", "m68k-unknown-linux-gnu",
    "sparcv9-sun-solaris", "hexagon", "lanai", "ve", "systemz-ibm-zos", "x86_64",
    "nonsense-unknown-nowhere", "-", "x86_64-unknown-linux-gnu-extra-parts",
]

CPUS = ["", "native", "generic", "x86-64-v3", "skylake", "apple-m1", "cortex-a72", "sifive-u74",
        "not-a-cpu", "help"]

FEATURES = ["", "+avx2", "-sse2,+avx", "+neon", "+v8.2a,+sve", "+m,+a,+f,+d", "+simd128",
            "avx2", "+no-such-feature", ",,+avx2,", "+", "-", "+help"]


def target_specs():
    for triple in TRIPLES:
        yield {"triple": triple}
    for cpu, features in itertools.product(CPUS, FEATURES):
        yield {"triple": "x86_64-unknown-linux-gnu", "cpu": cpu, "features": features}
    for cpu, features in itertools.product(CPUS, FEATURES):
        yield {"triple": "aarch64-unknown-linux-gnu", "cpu": cpu, "features": features}
    for features in FEATURES:
        yield {"triple": "riscv64-unknown-linux-gnu", "features": features}
        yield {"triple": "wasm32-unknown-unknown", "features": features}


def module_lists():
    for m in range(NUM_MODULES):
        yield [bytes([m])]
    yield [bytes([PLAIN]), bytes([CONFLICTING])]
    yield [bytes([CONFLICTING]), bytes([PLAIN])]
    yield [bytes([USES_F]), bytes([PLAIN])]
    yield [bytes([USES_F]), bytes([PLAIN]), bytes([MERGEABLE])]
    yield [bytes([X86_PIC]), bytes([PLAIN])]
    yield [bytes([X86_PIC]), bytes([AARCH64_LARGE])]
    yield [bytes([PLAIN]), bytes([UNVERIFIABLE])]
    yield [bytes([PLAIN]), bytes([NUM_MODULES])]
    yield [b""]
    yield ["define void @f() {\n  ret void\n}\n"]


def requests():
    yield Encoder().u8(RequestKind.INFO).build()
    yield Encoder().u8(RequestKind.LIST_TARGETS).build()
    for spec in target_specs():
        yield encode_target_spec(Encoder().u8(RequestKind.DESCRIBE_TARGET), **spec).build()

    for modules in module_lists():
        for link_only_needed in (False, True):
            yield optimize_body(modules, link_only_needed=link_only_needed)
            yield compile_body(modules, link_only_needed=link_only_needed)
    for modules in ([bytes([PLAIN])], [bytes([USES_F]), bytes([PLAIN])], [bytes([X86_PIC])],
                    [bytes([MERGEABLE])]):
        for pipeline in PIPELINES:
            yield optimize_body(modules, pipeline=pipeline)
        yield optimize_body(modules, pipeline="default<O2>", preserve=["entry", "f", "missing"],
                            output_format=OutputFormat.BITCODE)
        yield optimize_body(modules, pipeline="default<O3>", loop_interleaving=False,
                            loop_unrolling=True, merge_functions=True, inliner_threshold=-1)
        yield optimize_body(modules, pipeline="inline", inliner_threshold=1000)
        yield optimize_body(modules, pipeline="inline", inliner_threshold=-2)
        yield optimize_body(modules, preserve=[])
    for spec in itertools.islice(target_specs(), 0, None, 3):
        yield optimize_body([bytes([PLAIN])], target=spec, pipeline="default<O1>")

    for triple in TRIPLES:
        for kind in OutputKind:
            yield compile_body([bytes([PLAIN])], target={"triple": triple}, output_kind=kind)
    for m in range(NUM_MODULES):
        for kind in OutputKind:
            yield compile_body([bytes([m])], output_kind=kind,
                               optimize={"pipeline": "default<O2>"})
    for triple in ("x86_64-unknown-linux-gnu", "i686-unknown-linux-gnu",
                   "aarch64-unknown-linux-gnu", "arm64-apple-macosx", "thumbv7m-none-eabi",
                   "powerpc-unknown-linux-gnu", "powerpc-ibm-aix", "loongarch32-unknown-elf",
                   "m68k-unknown-linux-gnu", "riscv64-unknown-linux-gnu"):
        for reloc, code in itertools.product(RelocModel, CodeModel):
            yield compile_body([bytes([PLAIN])], target={"triple": triple}, reloc_model=reloc,
                               code_model=code)
    for level in OptLevel:
        for sections in (None, False, True):
            yield compile_body([bytes([X86_PIC])], opt_level=level, function_sections=sections,
                               data_sections=sections)
    for modules in ([bytes([MACHO_DATA])], [bytes([AARCH64_LARGE])], [bytes([RISCV_ABI])]):
        for reloc in RelocModel:
            yield compile_body(modules, reloc_model=reloc, output_kind=OutputKind.ASSEMBLY)
    for m in range(NUM_MODULES):
        for fmt in OutputFormat:
            yield compile_body([bytes([m])], final_module=fmt)

    # Malformed ones.
    yield b""
    yield bytes([0])
    yield bytes([6])
    yield bytes([RequestKind.INFO, 0])
    yield bytes([RequestKind.DESCRIBE_TARGET, 2])
    yield bytes([RequestKind.OPTIMIZE]) + struct.pack("<I", 0xFFFFFFFF)
    yield bytes([RequestKind.COMPILE]) + struct.pack("<I", 0)


def dictionary_entries():
    words = set()
    for triple in TRIPLES:
        if triple:
            words.add(triple)
    words.update(c for c in CPUS if c)
    words.update(f for f in FEATURES if f)
    words.update(p for p in PIPELINES if p)
    words.update(["entry", "helper", "unused"])
    for word in sorted(words):
        data = word.encode()
        yield data
        # With its length in front, so that it can stand in for a whole string field.
        yield struct.pack("<I", len(data)) + data


def escape(data):
    return "".join(chr(b) if 0x20 <= b < 0x7F and b not in b'"\\' else f"\\x{b:02x}"
                   for b in data)


def main():
    if len(sys.argv) != 2:
        sys.exit(f"usage: {sys.argv[0]} <directory>")
    out = pathlib.Path(sys.argv[1])
    corpus = out / "corpus"
    corpus.mkdir(parents=True, exist_ok=True)
    count = 0
    for count, body in enumerate(dict.fromkeys(requests()), 1):
        (corpus / f"seed-{count:04}").write_bytes(body)
    with open(out / "coop.dict", "w") as f:
        for data in dictionary_entries():
            f.write(f'"{escape(data)}"\n')
    print(f"{count} requests in {corpus}, dictionary in {out / 'coop.dict'}")


if __name__ == "__main__":
    main()
