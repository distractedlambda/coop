#!/bin/sh
# A stand-in for coop that misbehaves, for the tests of the Rhombus library. It
# reads the Info request (5 bytes) and answers with Info's frozen prefix, then
# does what its argument says:
#   version2  the prefix says protocol version 2
#   garbage   also answers the next request with an invalid status
#   silent    never answers again
#   dies      reads the next request and exits with status 3
set -eu
head -c 5 > /dev/null
# The version byte is an escape sequence for printf to expand.
# shellcheck disable=SC2059
info() { printf '\011\000\000\000\000\000\000\000\000'"$1"'\000\000\000'; }
case "$1" in
  version2) info '\002' ;;
  garbage) info '\001'; printf '\005\000\000\000\002\000\000\000\000' ;;
  silent) info '\001' ;;
  dies) info '\001'; head -c 5 > /dev/null; echo "fake-coop: dying" >&2; exit 3 ;;
esac
cat > /dev/null
