#!/usr/bin/env bash
# Prints the GitHub Actions cache key and paths of a build configuration's LLVM prefix, as made by
# build-llvm.sh with its defaults; both the jobs that build prefixes and the jobs that use them
# call it, so they agree. The output goes to $GITHUB_OUTPUT (as the outputs `key` and `paths`), or
# to stdout outside of GitHub Actions.
#
# Usage: llvm-cache.sh --config test|release|hardened
#
# The key covers what goes into a prefix: the files that make it (hashed), the platform, and the
# toolchain. On Linux, that is the clang that install-toolchain.sh installs, which counts by its
# major version only (CI_CLANG_MAJOR in versions.sh): patch releases of clang read each other's
# bitcode, which is what ThinLTO links need, and apt.llvm.org replaces them as they come out. So
# the key is known before the toolchain is installed, and jobs that find their prefix cached
# needn't install it. On macOS, it is Xcode's clang (clang++ from CXX, else on PATH), which counts
# by its full build number. The caches of musl builds also hold the sysroot the prefix was built
# against: its packages aren't pinned (see make-musl-sysroot.sh), and coop must be built against
# the same headers and libraries as LLVM.
set -euo pipefail

script_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
repo_dir=$(cd "$script_dir/../.." && pwd)
source "$script_dir/../versions.sh"

# Bump to invalidate every cache entry by hand.
epoch=1

config=
while [[ $# -gt 0 ]]; do
  case "$1" in
    --config) config=$2; shift 2 ;;
    -h|--help) sed -n '2,17p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 1 ;;
  esac
done
case "$config" in
  test|release|hardened) ;;
  *) echo "--config must be test, release, or hardened" >&2; exit 1 ;;
esac

os=$(uname -s)
arch=$(uname -m)
case "$os" in
  Linux)
    toolchain=clang$CI_CLANG_MAJOR
    ;;
  Darwin)
    cxx=${CXX:-clang++}
    # "Apple clang version 17.0.0 (clang-1700.0.13.5)" -> apple-clang-1700.0.13.5
    toolchain=$("$cxx" --version | sed -n '1s/^Apple clang.*(\(clang-[0-9.]*\)).*$/apple-\1/p')
    [[ -n "$toolchain" ]] || { echo "can't identify $cxx as Apple's clang" >&2; exit 1; }
    ;;
  *)
    echo "unsupported OS: $os" >&2
    exit 1
    ;;
esac

inputs=(
  scripts/build-llvm.sh
  scripts/make-musl-sysroot.sh
  scripts/versions.sh
  cmake/musl-toolchain.cmake
  cmake/ubsan-ignorelist.txt
)
if command -v shasum >/dev/null; then sha256=(shasum -a 256); else sha256=(sha256sum); fi
hash=$(cd "$repo_dir" && cat "${inputs[@]}" | "${sha256[@]}" | cut -c 1-16)

key="llvm-$epoch-$config-$(echo "$os" | tr '[:upper:]' '[:lower:]')-$arch-$toolchain-$hash"
paths=(".llvm/$config")
if [[ "$os" == Linux && "$config" != test ]]; then
  paths+=(.llvm/musl-sysroot)
fi

{
  echo "key=$key"
  echo "paths<<END_OF_PATHS"
  printf '%s\n' "${paths[@]}"
  echo "END_OF_PATHS"
} >> "${GITHUB_OUTPUT:-/dev/stdout}"
