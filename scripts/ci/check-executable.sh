#!/usr/bin/env bash
# Checks a coop executable of the release or hardened preset (with split debug info) before it is
# shipped:
#
# - Linux: it is fully static (no program interpreter, no dynamic segment) and has a
#   .gnu_debuglink section, and <exe>.debug has coop's own debug info.
# - macOS: it links only system libraries (from /usr/lib and /System/Library), its code signature
#   is valid (strip has to keep the linker's ad-hoc signature intact), and <exe>.dSYM has the same
#   UUID and coop's own debug info (dsymutil finds that only in the LTO objects the link keeps).
#
# On Linux it needs llvm-readelf and llvm-dwarfdump on PATH (install-toolchain.sh puts them there);
# on macOS, Xcode's tools.
#
# Usage: check-executable.sh <exe>
set -euo pipefail

exe=${1:?usage: check-executable.sh <exe>}
[[ -x "$exe" ]] || { echo "$exe isn't an executable file" >&2; exit 1; }

fail() {
  echo "$exe: $*" >&2
  exit 1
}

# A function of coop's own (not LLVM's or the C library's), whose DIE shows that the debug info
# covers coop's sources.
coop_function=readOptimizeOptions
has_coop_debug_info() {
  local dies
  dies=$("$@" --name="$coop_function")
  grep -q DW_TAG_subprogram <<< "$dies"
}

case "$(uname -s)" in
  Linux)
    headers=$(llvm-readelf --program-headers --section-headers "$exe")
    ! grep -qE '^ *INTERP ' <<< "$headers" || fail "has a program interpreter (isn't static)"
    ! grep -qE '^ *DYNAMIC ' <<< "$headers" || fail "has a dynamic segment (isn't static)"
    grep -q ' \.gnu_debuglink ' <<< "$headers" || fail "has no .gnu_debuglink section"
    ! grep -qE ' \.debug_info ' <<< "$headers" || fail "still has debug info"
    debug=$exe.debug
    [[ -f "$debug" ]] || fail "has no debug file $debug"
    has_coop_debug_info llvm-dwarfdump "$debug" || fail "$debug lacks coop's debug info"
    echo "$exe: fully static, with debug info in $debug"
    ;;
  Darwin)
    # The first line names the file itself; the rest are its libraries.
    libraries=$(otool -L "$exe" | tail -n +2 | awk '{ print $1 }')
    echo "$exe links:"
    while read -r library; do
      echo "  $library"
      case "$library" in
        /usr/lib/* | /System/Library/*) ;;
        *) fail "links $library, which isn't a system library" ;;
      esac
    done <<< "$libraries"
    codesign --verify --verbose "$exe" || fail "has an invalid code signature"
    debug=$exe.dSYM
    [[ -d "$debug" ]] || fail "has no debug info bundle $debug"
    exe_uuid=$(dwarfdump --uuid "$exe" | awk '{ print $2 }')
    debug_uuid=$(dwarfdump --uuid "$debug" | awk '{ print $2 }')
    [[ -n "$exe_uuid" && "$exe_uuid" == "$debug_uuid" ]] ||
      fail "has UUID '$exe_uuid', but $debug has '$debug_uuid'"
    has_coop_debug_info dwarfdump "$debug" || fail "$debug lacks coop's debug info"
    echo "$exe: links only system libraries, with debug info in $debug"
    ;;
  *)
    echo "unsupported OS: $(uname -s)" >&2
    exit 1
    ;;
esac
