#!/usr/bin/env bash
# Makes <dir>/coop-catalog-<name>.tar, where <name> is <tag> without its leading v, from the
# Racket packages in <dir> (every <package>.zip, with its .CHECKSUM, as racket-packages.sh makes
# them): a self-contained local catalog of a release, for trying it out with one download.
# It unpacks to
#
#   coop-catalog-<name>/
#     README.txt             how to install from it
#     pkg/<package>          the catalog (write-catalog.sh), with sources relative to it
#     packages/<package>.zip the packages, each with its .CHECKSUM
#
# It's a plain tar, since the packages are already compressed. Doesn't need Racket.
#
# Usage: catalog-archive.sh <tag> <dir>
set -euo pipefail

usage="usage: catalog-archive.sh <tag> <dir>"
tag=${1:?$usage}
dir=${2:?$usage}
script_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)

name=coop-catalog-${tag#v}
dir=$(cd "$dir" && pwd)
shopt -s nullglob
zips=("$dir"/*.zip)
[[ ${#zips[@]} -gt 0 ]] || { echo "no packages in $dir" >&2; exit 1; }
staging=$(mktemp -d)
trap 'rm -rf "$staging"' EXIT

mkdir -p "$staging/$name/packages"
for zip in "${zips[@]}"; do
  cp "$zip" "$zip.CHECKSUM" "$staging/$name/packages/"
done
"$script_dir/write-catalog.sh" "$staging/$name" "$staging/$name/packages"/*.zip
cat > "$staging/$name/README.txt" <<END
coop ${tag#v}: a package catalog holding the Rhombus library's packages (coop-lib, coop, and
coop-hardened) and the executables' packages for every platform, for installing this release
without the Racket package catalog. Its sources are relative, so it works from wherever this
directory is. In this directory:

  raco pkg install --catalog "file://\$PWD/" --auto coop-lib

installs the library and this platform's coop (coop instead of coop-lib adds the
documentation, and coop-hardened adds coop-hardened). --catalog replaces the configured
catalogs for that command, so the packages they need besides coop's own (base and rhombus-lib)
must already be installed, as they are in a Rhombus distribution.
END

tar -cf "$dir/$name.tar" -C "$staging" "$name"
ls -l "$dir/$name.tar"
