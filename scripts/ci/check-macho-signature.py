#!/usr/bin/env python3
"""Checks the ad-hoc code signature of a 64-bit Mach-O executable without Apple's tools.

AArch64 macOS refuses to run executables without a valid signature, and linkers sign ad hoc:
the signature is a CodeDirectory of SHA-256 hashes of the file's pages up to the signature
itself. Tools that edit an executable afterwards (strip) must recompute it. This recomputes the
hashes and compares them with the CodeDirectory's, as `codesign --verify` would for such a
signature (which has no other blobs: no requirements, entitlements, or certificates). macOS's
own check-executable.sh step runs codesign itself; this is for cross builds on Linux.

Usage: check-macho-signature.py <exe>
"""

import hashlib
import struct
import sys

LC_CODE_SIGNATURE = 0x1D
CSMAGIC_EMBEDDED_SIGNATURE = 0xFADE0CC0
CSMAGIC_CODEDIRECTORY = 0xFADE0C02
CSSLOT_CODEDIRECTORY = 0
CS_ADHOC = 0x2
CS_LINKER_SIGNED = 0x20000
CS_HASHTYPE_SHA256 = 2


def fail(exe, message):
    sys.exit(f"{exe}: {message}")


def main():
    if len(sys.argv) != 2:
        sys.exit("usage: check-macho-signature.py <exe>")
    exe = sys.argv[1]
    with open(exe, "rb") as f:
        data = f.read()

    magic, _, _, _, ncmds, _, _, _ = struct.unpack_from("<8I", data, 0)
    if magic != 0xFEEDFACF:
        fail(exe, "isn't a 64-bit little-endian Mach-O file")
    offset = 32
    signature = None
    for _ in range(ncmds):
        cmd, cmdsize = struct.unpack_from("<2I", data, offset)
        if cmd == LC_CODE_SIGNATURE:
            signature = struct.unpack_from("<2I", data, offset + 8)
        offset += cmdsize
    if signature is None:
        fail(exe, "has no code signature")
    dataoff, datasize = signature
    if dataoff + datasize > len(data):
        fail(exe, "has a code signature beyond the end of the file")

    blob_magic, _, count = struct.unpack_from(">3I", data, dataoff)
    if blob_magic != CSMAGIC_EMBEDDED_SIGNATURE:
        fail(exe, f"has a code signature with the wrong magic number {blob_magic:#x}")
    blobs = dict(struct.unpack_from(">2I", data, dataoff + 12 + 8 * i) for i in range(count))
    if set(blobs) != {CSSLOT_CODEDIRECTORY}:
        fail(exe, f"has a code signature with blobs {sorted(blobs)}, not only a CodeDirectory")
    cd = dataoff + blobs[CSSLOT_CODEDIRECTORY]
    (cd_magic, _, _, flags, hash_offset, _, special_slots, code_slots, code_limit, hash_size,
     hash_type, _, page_shift) = struct.unpack_from(">9I4B", data, cd)
    if cd_magic != CSMAGIC_CODEDIRECTORY:
        fail(exe, f"has a CodeDirectory with the wrong magic number {cd_magic:#x}")
    if flags & (CS_ADHOC | CS_LINKER_SIGNED) != CS_ADHOC | CS_LINKER_SIGNED:
        fail(exe, f"isn't signed ad hoc by the linker (flags {flags:#x})")
    if hash_type != CS_HASHTYPE_SHA256 or hash_size != 32:
        fail(exe, f"has hashes of type {hash_type} and size {hash_size}, not SHA-256")
    if special_slots != 0:
        fail(exe, f"has {special_slots} special slots, which an ad-hoc signature shouldn't")
    if code_limit != dataoff:
        fail(exe, f"has a signature covering {code_limit} bytes, but it starts at {dataoff}")
    page_size = 1 << page_shift
    if code_slots != -(-code_limit // page_size):
        fail(exe, f"has {code_slots} hashes for {code_limit} bytes in pages of {page_size}")

    for i in range(code_slots):
        page = data[i * page_size:min((i + 1) * page_size, code_limit)]
        expected = data[cd + hash_offset + 32 * i:cd + hash_offset + 32 * (i + 1)]
        if hashlib.sha256(page).digest() != expected:
            fail(exe, f"has the wrong hash for page {i} of its code signature")
    print(f"{exe}: valid ad-hoc signature ({code_slots} pages of {page_size} bytes)")


if __name__ == "__main__":
    main()
