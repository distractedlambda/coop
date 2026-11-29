#!/usr/bin/env bash
# Checks that coop's version (in CMakeLists.txt) is a valid Racket version, since it is also the
# Rhombus packages' version, and that the packages agree: each declares it as its own version,
# and requires it of the other coop packages it depends on. With --tag, also checks that a
# release's tag is v<version>. With --print, only prints the version.
#
# Usage: check-version.sh [--print | --tag <tag>]
set -euo pipefail

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)

version=$(sed -n 's/^project(coop VERSION \([^ ]*\) .*/\1/p' "$repo/CMakeLists.txt")
# Racket's version syntax: <major>.<minor>, or <major>.<minor>.<patch> with a nonzero <patch>
# (and a fourth part for Racket's own development builds, which coop doesn't use).
if ! [[ "$version" =~ ^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(\.[1-9][0-9]*)?$ ]]; then
  echo "coop's version in CMakeLists.txt, '$version', isn't a valid Racket version" >&2
  exit 1
fi

tag=
case "${1:-}" in
  --print) echo "$version"; exit 0 ;;
  --tag) tag=${2:?--tag needs a tag} ;;
  "") ;;
  *) echo "usage: check-version.sh [--print | --tag <tag>]" >&2; exit 1 ;;
esac

status=0
for pkg in coop-lib coop coop-hardened; do
  info=$repo/rhombus/$pkg/info.rkt
  if ! grep -q "^(define version \"$version\")$" "$info"; then
    echo "rhombus/$pkg/info.rkt doesn't declare version \"$version\"" >&2
    status=1
  fi
  # Dependencies on other coop packages, e.g. ("coop-lib" #:version "0.1").
  while IFS= read -r line; do
    if ! [[ "$line" == *"#:version \"$version\""* ]]; then
      echo "rhombus/$pkg/info.rkt needs version \"$version\" of each coop package: $line" >&2
      status=1
    fi
  done < <(grep -v '(define implies' "$info" | grep -o '("coop[^"]*"[^)]*)' || true)
done
if [[ -n "$tag" && "$tag" != "v$version" ]]; then
  echo "the tag $tag doesn't match coop's version, $version" >&2
  status=1
fi
[[ "$status" == 0 ]] && echo "coop $version"
exit "$status"
