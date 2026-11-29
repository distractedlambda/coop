#!/usr/bin/env bash
# Runs the Rhombus library's tests (rhombus/coop/coop/tests) against a coop executable, installing
# the library (rhombus/coop-lib, as a link) first if it isn't installed. Needs raco on PATH, with
# the library's dependencies installed (see install-racket.sh).
#
# Usage: test-rhombus.sh <coop>
set -euo pipefail

coop=${1:?usage: test-rhombus.sh <coop>}
coop=$(cd "$(dirname "$coop")" && pwd)/$(basename "$coop")
repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)

installed=$(raco pkg show coop-lib)
if ! grep -q '^ *coop-lib ' <<< "$installed"; then
  raco pkg install --auto --batch --no-docs --link "$repo/rhombus/coop-lib"
fi
COOP=$coop raco test "$repo/rhombus/coop/coop/tests"
