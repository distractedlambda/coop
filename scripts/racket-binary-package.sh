#!/usr/bin/env bash
# Makes the Racket package that holds a coop executable for the Rhombus library: a directory
# <out-dir>/<name>-<platform>, where <name> is the executable's file name (coop or coop-hardened)
# and <platform> is the executable's platform as Racket's package system names it (e.g.,
# x86_64-linux, aarch64-macosx; see exe-platform.sh), which needn't be this machine's. The package
# has an info.rkt and the executable, in a collection of the package's name, where the library
# looks for it (see locate in rhombus/coop-lib/coop/private/process.rhm). Its version is coop's
# (from CMakeLists.txt).
#
# With --symlink, the package holds a symbolic link to the executable rather than a copy, for
# linking a development build into an installation (see scripts/link-dev-coop.sh).
#
# Prints the package directory.
#
# Usage: racket-binary-package.sh [--symlink] <exe> <out-dir>
set -euo pipefail

usage="usage: racket-binary-package.sh [--symlink] <exe> <out-dir>"
symlink=false
if [[ "${1:-}" == --symlink ]]; then
  symlink=true
  shift
fi
exe=${1:?$usage}
out_dir=${2:?$usage}
[[ -x "$exe" ]] || { echo "$exe isn't an executable file" >&2; exit 1; }
script_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)

name=$(basename "$exe")
case "$name" in
  coop) what="coop executable" ;;
  coop-hardened) what="hardened coop executable (with LLVM's assertions and trapping UBSan)" ;;
  *) echo "the executable must be coop or coop-hardened, not $name" >&2; exit 1 ;;
esac
platform=$("$script_dir/exe-platform.sh" --racket "$exe")
version=$("$script_dir/ci/check-version.sh" --print)
package=$name-$platform

mkdir -p "$out_dir"
dir=$(cd "$out_dir" && pwd)/$package
rm -rf "$dir"
mkdir "$dir"
cat > "$dir/info.rkt" <<EOF
#lang info

(define collection "$package")

(define version "$version")

(define deps '("base"))

(define pkg-desc "The $what for $platform, for the coop library (coop-lib)")

;; coop's own license and those of what it links; \`$name -licenses\` prints them all.
(define license
  '(MIT AND (Apache-2.0 WITH LLVM-exception) AND NCSA AND Spencer-94 AND BSD-3-Clause
    AND BSD-2-Clause AND Unicode-DFS-2015 AND Unicode-DFS-2016))
EOF
if [[ "$symlink" == true ]]; then
  ln -s "$(cd "$(dirname "$exe")" && pwd)/$name" "$dir/$name"
else
  cp -p "$exe" "$dir/$name"
fi
echo "$dir"
