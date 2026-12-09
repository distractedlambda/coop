#!/usr/bin/env bash
# Prints the GitHub Actions cache key and paths of a build configuration's coop build, as CI's
# `coop` jobs make it after it passes its checks and coop's own tests: the executable, and for
# release and hardened also the archives package.sh makes of it (in dist/). The `coop` jobs save
# it; when they find it cached, they reuse it instead of building and testing coop again, and the
# `rhombus` jobs test the Rhombus library against it. The output goes to $GITHUB_OUTPUT (as the
# outputs `key` and `paths`), or to stdout outside of GitHub Actions.
#
# Usage: coop-cache.sh --config test|release|hardened [--os linux|macos]
#
# --os is as for llvm-cache.sh; a cross build for macOS is the <config>-macos preset's.
#
# The key covers everything that goes into a build or decides whether it passes: the LLVM prefix's
# cache key (which covers the platform and the toolchain), coop's sources and build files, the
# license texts it embeds, its test suite, the scripts that check and package it, and the
# workflow. It doesn't cover the Rhombus library, so changes to the library alone reuse the cached
# builds. Files count as committed (or staged), which is all a CI checkout has.
set -euo pipefail

script_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
repo_dir=$(cd "$script_dir/../.." && pwd)

# Bump to invalidate every cache entry by hand.
epoch=1

config=
target_os=
while [[ $# -gt 0 ]]; do
  case "$1" in
    --config) config=$2; shift 2 ;;
    --os) target_os=$2; shift 2 ;;
    -h|--help) sed -n '2,17p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 1 ;;
  esac
done
case "$config" in
  test|release|hardened) ;;
  *) echo "--config must be test, release, or hardened" >&2; exit 1 ;;
esac

llvm_key=$(
  GITHUB_OUTPUT='' "$script_dir/llvm-cache.sh" --config "$config" ${target_os:+--os "$target_os"} |
    sed -n 's/^key=//p')
[[ -n "$llvm_key" ]] || { echo "llvm-cache.sh printed no key" >&2; exit 1; }

inputs=(
  CMakeLists.txt
  CMakePresets.json
  cmake
  licenses
  src
  tests
  scripts/exe-platform.sh
  scripts/ci/check-executable.sh
  scripts/ci/check-macho-signature.py
  scripts/ci/coop-cache.sh
  scripts/ci/install-toolchain.sh
  scripts/ci/llvm-cache.sh
  scripts/ci/package.sh
  .github/workflows/ci.yml
)
if command -v shasum >/dev/null; then sha256=(shasum -a 256); else sha256=(sha256sum); fi
hash=$(
  cd "$repo_dir"
  { echo "$llvm_key"; git ls-files --stage -- "${inputs[@]}"; } | "${sha256[@]}" | cut -c 1-16)

exe=coop
[[ "$config" != hardened ]] || exe=coop-hardened
preset=$config
[[ "$(uname -s)-$target_os" != Linux-macos ]] || preset=$config-macos
paths=("build/$preset/$exe")
[[ "$config" == test ]] || paths+=(dist)

{
  echo "key=coop-$epoch-${llvm_key#llvm-*-}-$hash"
  echo "paths<<END_OF_PATHS"
  printf '%s\n' "${paths[@]}"
  echo "END_OF_PATHS"
} >> "${GITHUB_OUTPUT:-/dev/stdout}"
