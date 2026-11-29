#!/usr/bin/env bash
# Packages a coop executable of the release or hardened preset into two archives in <out-dir>:
#
#   <name>-<arch>-<os>.tar.xz         <name>
#   <name>-<arch>-<os>-debug.tar.xz   <name>.debug (Linux) or <name>.dSYM (macOS)
#
# where <name> is the executable's file name (coop or coop-hardened), <arch> is x86_64 or aarch64,
# and <os> is linux or macos. Extracting both into the same directory puts the debug info where
# debuggers look for it. Run check-executable.sh first.
#
# On GitHub Actions, it sets the step outputs `archive` and `debug-archive` to their paths. With
# --existing, it only does that, for archives it made earlier (e.g., restored from a cache).
#
# Usage: package.sh [--existing] <exe> <out-dir>
set -euo pipefail

usage="usage: package.sh [--existing] <exe> <out-dir>"
existing=false
if [[ "${1:-}" == --existing ]]; then
  existing=true
  shift
fi
exe=${1:?$usage}
out_dir=${2:?$usage}

name=$(basename "$exe")
case "$(uname -s)" in
  Linux) os=linux; debug=$exe.debug ;;
  Darwin) os=macos; debug=$exe.dSYM ;;
  *) echo "unsupported OS: $(uname -s)" >&2; exit 1 ;;
esac
arch=$(uname -m)
[[ "$arch" != arm64 ]] || arch=aarch64
base=$name-$arch-$os

mkdir -p "$out_dir"
out_dir=$(cd "$out_dir" && pwd)
if [[ "$existing" == false ]]; then
  # GNU tar runs xz, which takes XZ_OPT; macOS's tar compresses by itself, on one thread.
  export XZ_OPT=-T0
  tar -C "$(dirname "$exe")" -cJf "$out_dir/$base.tar.xz" "$name"
  tar -C "$(dirname "$debug")" -cJf "$out_dir/$base-debug.tar.xz" "$(basename "$debug")"
fi
ls -l "$out_dir/$base.tar.xz" "$out_dir/$base-debug.tar.xz"

if [[ -n "${GITHUB_OUTPUT:-}" ]]; then
  {
    echo "archive=$out_dir/$base.tar.xz"
    echo "debug-archive=$out_dir/$base-debug.tar.xz"
  } >> "$GITHUB_OUTPUT"
fi
