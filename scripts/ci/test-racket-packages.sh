#!/usr/bin/env bash
# Tests the Rhombus library's packages (as racket-packages.sh makes them) from a catalog, before
# they are published: installs coop-lib from it, checks that coop.Process finds the bundled coop
# (and only that one) and reports a missing coop-hardened; installs coop-hardened and checks that
# it finds that too; and then runs the library's tests (rhombus/coop/coop/tests, from this
# checkout) against the bundled executables. Needs raco on PATH (see install-racket.sh), in an
# installation without the library.
#
# Usage: test-racket-packages.sh <catalog-url>
set -euo pipefail

catalog=${1:?usage: test-racket-packages.sh <catalog-url>}
repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)

# So that coop.Process looks for the bundled executables.
unset COOP COOP_HARDENED

raco pkg install --batch --auto --no-docs --catalog "$catalog" coop-lib
racket "$repo/scripts/ci/check-bundled.rhm"
raco pkg install --batch --auto --no-docs --catalog "$catalog" coop-hardened
racket "$repo/scripts/ci/check-bundled.rhm" hardened
raco test "$repo/rhombus/coop/coop/tests"
