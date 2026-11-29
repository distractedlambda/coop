#!/usr/bin/env bash
# Installs Racket with Rhombus from an official Rhombus release (the "Rhombus + Racket minimal"
# distribution, which includes Rhombus's runtime libraries but no documentation) for the job that
# tests coop's Rhombus library. Linux (x86_64 or aarch64) only.
#
# The release is pinned here rather than in versions.sh, which every LLVM cache key hashes.
#
# On GitHub Actions, it puts Racket's bin directory on PATH for the job's later steps.
#
# Usage: install-racket.sh <dir>   (dir must not exist yet)
set -euo pipefail

# Rhombus release, the Racket version it's built on, and the SHA-256s of its installers (from the
# release's download page).
RHOMBUS_VERSION=1.1
RHOMBUS_RACKET_VERSION=9.3
rhombus_sha256() {
  case "$1" in
    x86_64) echo fe0aedda637d19f1dbbbe3647e57e6c56d4b157beeefc4228b733e6fcfad0da2 ;;
    aarch64) echo 825a472dacc61985a0f805e1dc51768912b5b8e6b63cf615f918deb350c60b48 ;;
  esac
}

dir=${1:?usage: install-racket.sh <dir>}
[[ ! -e "$dir" ]] || { echo "$dir already exists" >&2; exit 1; }

arch=$(uname -m)
case "$(uname -s)-$arch" in
  Linux-x86_64 | Linux-aarch64) ;;
  *)
    echo "unsupported platform: $(uname -s) $arch" >&2
    exit 1
    ;;
esac
sha=$(rhombus_sha256 "$arch")

installer=rhombus+racket-minimal-$RHOMBUS_VERSION+$RHOMBUS_RACKET_VERSION-$arch-linux-cs.sh
url=https://download.rhombus-lang.org/releases/$RHOMBUS_VERSION/installers/$installer

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
echo "downloading $url"
curl -fsSL -o "$tmp/$installer" "$url"
digest=$(sha256sum "$tmp/$installer")
if [[ "${digest%% *}" != "$sha" ]]; then
  echo "$installer has SHA-256 ${digest%% *}, expected $sha" >&2
  exit 1
fi
sh "$tmp/$installer" --create-dir --in-place --dest "$dir"

bin_dir=$(cd "$dir/bin" && pwd)
export PATH="$bin_dir:$PATH"
if [[ -n "${GITHUB_PATH:-}" ]]; then
  echo "$bin_dir" >> "$GITHUB_PATH"
fi

racket --version
raco pkg show rhombus-lib
