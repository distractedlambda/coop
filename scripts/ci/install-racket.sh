#!/usr/bin/env bash
# Installs Racket with Rhombus from an official Rhombus release (the "Rhombus + Racket minimal"
# distribution, which includes Rhombus's runtime libraries but no documentation) for the jobs that
# test coop's Rhombus library. Linux (x86_64 or aarch64) or macOS (aarch64).
#
# The release is pinned here rather than in versions.sh, which every LLVM cache key hashes.
#
# On GitHub Actions, it puts Racket's bin directory on PATH for the job's later steps.
#
# Usage: install-racket.sh <dir>   (dir must not exist yet)
set -euo pipefail

# Rhombus release, the Racket version it's built on, and its installers with their SHA-256s (from
# the release's download page).
RHOMBUS_VERSION=1.1
RHOMBUS_RACKET_VERSION=9.3
installer_prefix=rhombus+racket-minimal-$RHOMBUS_VERSION+$RHOMBUS_RACKET_VERSION
case "$(uname -s)-$(uname -m)" in
  Linux-x86_64)
    installer=$installer_prefix-x86_64-linux-cs.sh
    sha=fe0aedda637d19f1dbbbe3647e57e6c56d4b157beeefc4228b733e6fcfad0da2
    ;;
  Linux-aarch64)
    installer=$installer_prefix-aarch64-linux-cs.sh
    sha=825a472dacc61985a0f805e1dc51768912b5b8e6b63cf615f918deb350c60b48
    ;;
  Darwin-arm64)
    installer=$installer_prefix-aarch64-macosx-cs.dmg
    sha=577f56ab06a25859eb26fe13de72173b14f4fce17e04a36d464b8b910ba10358
    ;;
  *)
    echo "unsupported platform: $(uname -s) $(uname -m)" >&2
    exit 1
    ;;
esac
url=https://download.rhombus-lang.org/releases/$RHOMBUS_VERSION/installers/$installer

dir=${1:?usage: install-racket.sh <dir>}
[[ ! -e "$dir" ]] || { echo "$dir already exists" >&2; exit 1; }

tmp=$(mktemp -d)
mounted=
cleanup() {
  [[ -z "$mounted" ]] || hdiutil detach -quiet "$mounted" || true
  rm -rf "$tmp"
}
trap cleanup EXIT
echo "downloading $url"
curl -fsSL -o "$tmp/$installer" "$url"
if command -v shasum >/dev/null; then sha256=(shasum -a 256); else sha256=(sha256sum); fi
digest=$("${sha256[@]}" "$tmp/$installer")
if [[ "${digest%% *}" != "$sha" ]]; then
  echo "$installer has SHA-256 ${digest%% *}, expected $sha" >&2
  exit 1
fi
case "$installer" in
  *.sh)
    sh "$tmp/$installer" --create-dir --in-place --dest "$dir"
    ;;
  *.dmg)
    # The disk image holds the (relocatable) installation as the folder "Racket v<version>".
    mounted=$tmp/mnt
    mkdir "$mounted"
    hdiutil attach -quiet -nobrowse -readonly -mountpoint "$mounted" "$tmp/$installer"
    ditto "$mounted/Racket v$RHOMBUS_RACKET_VERSION" "$dir"
    ;;
esac

bin_dir=$(cd "$dir/bin" && pwd)
export PATH="$bin_dir:$PATH"
if [[ -n "${GITHUB_PATH:-}" ]]; then
  echo "$bin_dir" >> "$GITHUB_PATH"
fi

racket --version
raco pkg show rhombus-lib
