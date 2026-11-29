#!/usr/bin/env bash
# Packages a coop executable of the release or hardened preset into two archives in <out-dir>:
#
#   <name>-<arch>-<os>.tar.xz         <name>-<arch>-<os>/{<name>,LICENSE}
#   <name>-<arch>-<os>-debug.tar.xz   <name>-<arch>-<os>/<name>.debug (Linux) or <name>.dSYM (macOS)
#
# where <name> is the executable's file name (coop or coop-hardened), <arch> is x86_64 or aarch64,
# and <os> is linux or macos. Extracting both into the same directory puts the debug info where
# debuggers look for it. Run check-executable.sh first.
#
# On GitHub Actions, it sets the step outputs `archive` and `debug-archive` to their paths.
#
# Usage: package.sh <exe> <out-dir>
set -euo pipefail

exe=${1:?usage: package.sh <exe> <out-dir>}
out_dir=${2:?usage: package.sh <exe> <out-dir>}
repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)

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
staging=$(mktemp -d)
trap 'rm -rf "$staging"' EXIT

mkdir "$staging/$base" "$staging/$base-debug"
cp "$exe" "$repo/LICENSE" "$staging/$base/"
mkdir "$staging/$base-debug/$base"
cp -R "$debug" "$staging/$base-debug/$base/"

# GNU tar runs xz, which takes XZ_OPT; macOS's tar compresses by itself, on one thread.
export XZ_OPT=-T0
tar -C "$staging" -cJf "$out_dir/$base.tar.xz" "$base"
tar -C "$staging/$base-debug" -cJf "$out_dir/$base-debug.tar.xz" "$base"
ls -l "$out_dir/$base.tar.xz" "$out_dir/$base-debug.tar.xz"

if [[ -n "${GITHUB_OUTPUT:-}" ]]; then
  {
    echo "archive=$out_dir/$base.tar.xz"
    echo "debug-archive=$out_dir/$base-debug.tar.xz"
  } >> "$GITHUB_OUTPUT"
fi
