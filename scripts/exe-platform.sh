#!/usr/bin/env bash
# Prints the platform that a coop executable is for, read from its header rather than taken from
# the host (macOS executables are cross-compiled on Linux): <arch>-<os>, where <arch> is x86_64 or
# aarch64 and <os> is linux (64-bit little-endian ELF) or macos (64-bit Mach-O). With --racket,
# prints it as Racket's package system names platforms (system-library-subpath), e.g.,
# x86_64-linux or aarch64-macosx.
#
# Usage: exe-platform.sh [--racket] <exe>
set -euo pipefail

usage="usage: exe-platform.sh [--racket] <exe>"
racket=false
if [[ "${1:-}" == --racket ]]; then
  racket=true
  shift
fi
exe=${1:?$usage}
[[ -f "$exe" ]] || { echo "$exe isn't a file" >&2; exit 1; }

# The first 20 bytes as hex digits: ELF's e_machine is at offset 18 (after the 16-byte e_ident
# and the 2-byte e_type), and Mach-O's cputype at offset 4, after the magic number.
header=$(od -An -tx1 -N20 "$exe" | tr -d ' \n')
case "${header:0:8}" in
  7f454c46)
    # e_ident: 64-bit (2), little-endian (1).
    [[ "${header:8:4}" == 0201 ]] ||
      { echo "$exe isn't a 64-bit little-endian ELF file" >&2; exit 1; }
    os=linux
    case "${header:36:4}" in
      3e00) arch=x86_64 ;;
      b700) arch=aarch64 ;;
      *) echo "$exe has the unknown ELF machine 0x${header:38:2}${header:36:2}" >&2; exit 1 ;;
    esac
    ;;
  cffaedfe)
    os=macos
    case "${header:8:8}" in
      07000001) arch=x86_64 ;;
      0c000001) arch=aarch64 ;;
      *) echo "$exe has the unknown Mach-O CPU type ${header:8:8} (bytes)" >&2; exit 1 ;;
    esac
    ;;
  *)
    echo "$exe is neither a 64-bit ELF nor a 64-bit Mach-O file" >&2
    exit 1
    ;;
esac

if [[ "$racket" == true && "$os" == macos ]]; then
  echo "$arch-macosx"
else
  echo "$arch-$os"
fi
