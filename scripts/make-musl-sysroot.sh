#!/usr/bin/env bash
# Assembles a musl sysroot for building fully static Linux executables with the host's clang:
# an Alpine minirootfs plus Alpine's musl, GCC, and libstdc++ development packages (clang takes
# the C++ standard library, crt objects, and libgcc from the sysroot's GCC installation).
#
# The packages are installed by running the minirootfs's own `apk` through its musl dynamic
# loader, so the host needs no Alpine tooling, but it must have the same architecture as the
# sysroot. Package scripts are not run.
#
# Usage: make-musl-sysroot.sh --out DIR [--work-dir DIR]
set -euo pipefail

script_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
repo_dir=$(dirname "$script_dir")
source "$script_dir/versions.sh"

out=
work_dir="$repo_dir/.llvm"

usage() {
  sed -n '2,10p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
  exit "${1:-0}"
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --out) out=$2; shift 2 ;;
    --work-dir) work_dir=$2; shift 2 ;;
    -h|--help) usage ;;
    *) echo "unknown argument: $1" >&2; usage 1 ;;
  esac
done
[[ -n "$out" ]] || { echo "--out is required" >&2; usage 1; }

arch=$(uname -m)
case "$arch" in
  aarch64|x86_64) ;;
  *) echo "unsupported architecture: $arch" >&2; exit 1 ;;
esac
[[ "$(uname -s)" == Linux ]] || { echo "musl sysroots can only be made on Linux" >&2; exit 1; }

sha_var="ALPINE_MINIROOTFS_SHA256_$arch"
tarball="alpine-minirootfs-$ALPINE_VERSION-$arch.tar.gz"
branch="v${ALPINE_VERSION%.*}"
url="https://dl-cdn.alpinelinux.org/alpine/$branch/releases/$arch/$tarball"

mkdir -p "$work_dir/downloads"
if ! echo "${!sha_var}  $work_dir/downloads/$tarball" | sha256sum -c --status 2>/dev/null; then
  echo "downloading $url"
  curl -fsSL -o "$work_dir/downloads/$tarball.part" "$url"
  echo "${!sha_var}  $work_dir/downloads/$tarball.part" | sha256sum -c --quiet
  mv "$work_dir/downloads/$tarball.part" "$work_dir/downloads/$tarball"
fi

rm -rf "$out"
mkdir -p "$out"
tar -xzf "$work_dir/downloads/$tarball" -C "$out"
out=$(cd "$out" && pwd)

# The minirootfs's /etc/apk/repositories already names the main and community repositories of
# its branch, and its /etc/apk/keys verifies them.
"$out/lib/ld-musl-$arch.so.1" --library-path "$out/lib:$out/usr/lib" "$out/sbin/apk" \
  --root "$out" --keys-dir "$out/etc/apk/keys" --repositories-file "$out/etc/apk/repositories" \
  --no-scripts --no-cache --update-cache \
  add musl-dev g++ linux-headers

# Record exactly what was installed, so caches can be keyed on it.
"$out/lib/ld-musl-$arch.so.1" --library-path "$out/lib:$out/usr/lib" "$out/sbin/apk" \
  --root "$out" list --installed 2>/dev/null | sort > "$out/coop-sysroot-packages.txt"

echo "musl sysroot ready in $out"
