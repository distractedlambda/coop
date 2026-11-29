#!/usr/bin/env bash
# Makes the Rhombus library's packages as zip archives, each with the .CHECKSUM file that the
# package system expects next to an archive: in <out-dir>, the packages of this platform's
# executables,
#
#   coop-<platform>.zip            coop (see racket-binary-package.sh)
#   coop-hardened-<platform>.zip   coop-hardened
#
# where <platform> is this machine's, as the package system names it; and with --sources <dir>,
# in <dir>, the source packages of rhombus/coop-lib, rhombus/coop, and rhombus/coop-hardened
# (coop-lib.zip, coop.zip, coop-hardened.zip; files that git doesn't track are left out). With
# --catalog <dir>, it also writes a catalog in <dir> for all of them, with sources relative to the
# catalog, for installing them before they are published (raco pkg install --catalog
# file://<dir> ...). Checks the packages' versions first (check-version.sh). Needs raco on PATH.
#
# Usage: racket-packages.sh [--sources <dir>] [--catalog <dir>] <out-dir> <coop> <coop-hardened>
set -euo pipefail

usage="usage: racket-packages.sh [--sources <dir>] [--catalog <dir>] <out-dir> <coop> <coop-hardened>"
sources=
catalog=
while [[ "${1:-}" == --* ]]; do
  case "$1" in
    --sources) sources=${2:?$usage}; shift 2 ;;
    --catalog) catalog=${2:?$usage}; shift 2 ;;
    *) echo "$usage" >&2; exit 1 ;;
  esac
done
out_dir=${1:?$usage}
coop=${2:?$usage}
coop_hardened=${3:?$usage}
script_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
repo=$(cd "$script_dir/../.." && pwd)

"$script_dir/check-version.sh"
mkdir -p "$out_dir"
out_dir=$(cd "$out_dir" && pwd)
staging=$(mktemp -d)
trap 'rm -rf "$staging"' EXIT

# raco pkg create names an archive after the directory, which is the package's name.
for exe in "$coop" "$coop_hardened"; do
  raco pkg create --format zip --dest "$out_dir" \
    "$("$repo/scripts/racket-binary-package.sh" "$exe" "$staging")"
done
ls -l "$out_dir"
dirs=("$out_dir")
if [[ -n "$sources" ]]; then
  mkdir -p "$sources"
  sources=$(cd "$sources" && pwd)
  for pkg in coop-lib coop coop-hardened; do
    # Without compiled files and other untracked leftovers.
    mkdir "$staging/$pkg"
    (cd "$repo/rhombus/$pkg" && git ls-files -z | tar --null -T - -cf -) |
      tar -xf - -C "$staging/$pkg"
    raco pkg create --format zip --dest "$sources" "$staging/$pkg"
  done
  ls -l "$sources"
  dirs+=("$sources")
fi

if [[ -n "$catalog" ]]; then
  mkdir -p "$catalog/pkg"
  catalog=$(cd "$catalog" && pwd)
  for dir in "${dirs[@]}"; do
    for zip in "$dir"/*.zip; do
      pkg=$(basename "$zip" .zip)
      # A relative source is relative to the catalog's URL (as in Racket's release catalogs).
      source=$(python3 -c 'import os, sys; print(os.path.relpath(sys.argv[1], sys.argv[2]))' \
        "$zip" "$catalog")
      printf '#hash((name . "%s") (source . "%s") (checksum . "%s"))\n' \
        "$pkg" "$source" "$(cat "$zip.CHECKSUM")" > "$catalog/pkg/$pkg"
    done
  done
  echo "catalog: $catalog"
fi
