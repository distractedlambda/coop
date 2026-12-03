#!/usr/bin/env bash
# Writes a package catalog in <catalog-dir> (a directory catalog: a file pkg/<name> per package)
# for the given package archives, as racket-packages.sh makes them: each <name>.zip, with its
# .CHECKSUM next to it. Sources are relative to the catalog (as in Racket's release catalogs),
# so the catalog and the archives can move together. Install from it with raco pkg install
# --catalog file://<catalog-dir>/ ... (the URL must end in /). Doesn't need Racket.
#
# Usage: write-catalog.sh <catalog-dir> <zip>...
set -euo pipefail

usage="usage: write-catalog.sh <catalog-dir> <zip>..."
catalog=${1:?$usage}
shift
[[ $# -gt 0 ]] || { echo "$usage" >&2; exit 1; }

mkdir -p "$catalog/pkg"
catalog=$(cd "$catalog" && pwd)
for zip in "$@"; do
  pkg=$(basename "$zip" .zip)
  # A relative source is relative to the catalog's URL.
  source=$(python3 -c 'import os, sys; print(os.path.relpath(sys.argv[1], sys.argv[2]))' \
    "$zip" "$catalog")
  printf '#hash((name . "%s") (source . "%s") (checksum . "%s"))\n' \
    "$pkg" "$source" "$(cat "$zip.CHECKSUM")" > "$catalog/pkg/$pkg"
done
echo "catalog: $catalog"
