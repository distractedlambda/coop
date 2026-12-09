#!/usr/bin/env bash
# Sets coop's version everywhere it appears: in CMakeLists.txt, as each Rhombus package's own
# version, and as the version each package requires of the other coop packages it depends on;
# then checks the result with ci/check-version.sh. The version must be a valid Racket version
# (see docs/releasing.md). Doesn't commit or tag anything.
#
# Usage: set-version.sh <version>
set -euo pipefail

version=${1:?usage: set-version.sh <version>}
repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
check=$repo/scripts/ci/check-version.sh

"$check" --valid "$version"
old=$("$check" --print)

# Applies sed expressions to a file in place, portably (BSD and GNU sed spell -i differently).
edit() {
  local file=$1 tmp
  shift
  tmp=$(mktemp)
  sed "$@" "$file" > "$tmp"
  cat "$tmp" > "$file"
  rm -f "$tmp"
}

# Every place is rewritten even if CMakeLists.txt already has the version, which brings the
# packages back into agreement if they have drifted. The version is validated above, so it has
# no characters special to sed.
edit "$repo/CMakeLists.txt" -e "s/^project(coop VERSION [^ ]* /project(coop VERSION $version /"
for pkg in coop-lib coop coop-hardened; do
  edit "$repo/rhombus/$pkg/info.rkt" \
    -e "s/^(define version \"[^\"]*\")$/(define version \"$version\")/" \
    -e "s/\((\"coop[^\"]*\"[^)]*#:version \)\"[^\"]*\"/\1\"$version\"/"
done
[[ "$version" == "$old" ]] || echo "changed coop's version from $old to $version"
# Fails if a place the expressions above don't recognize still has the old version.
"$check"
