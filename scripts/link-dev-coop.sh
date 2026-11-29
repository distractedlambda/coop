#!/usr/bin/env bash
# Installs development builds of coop as the packages that the Rhombus library's packages depend
# on (coop-<platform>, and coop-hardened-<platform> for coop-hardened), linked in place, so that a
# development installation of the library (with rhombus/coop-lib linked) has its dependencies
# before those packages are published, and so that coop.Process finds these builds when COOP (or
# COOP_HARDENED) isn't set. The packages hold symbolic links to the executables, in build/racket-dev,
# so rebuilding the executables needs no reinstall. Install them before rhombus/coop-lib.
#
# Usage: link-dev-coop.sh <exe>...   (e.g., build/release/coop build/hardened/coop-hardened)
set -euo pipefail

[[ $# -gt 0 ]] || { echo "usage: link-dev-coop.sh <exe>..." >&2; exit 1; }
repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)

installed=$(raco pkg show --all)
for exe in "$@"; do
  dir=$("$repo/scripts/racket-binary-package.sh" --symlink "$exe" "$repo/build/racket-dev")
  package=$(basename "$dir")
  if grep -q "^ $package\*\? " <<< "$installed"; then
    echo "$package is installed already; it now links to $exe"
  else
    raco pkg install --batch --link "$dir"
  fi
done
