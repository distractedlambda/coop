#!/usr/bin/env bash
# Checks that coop's version (in CMakeLists.txt) is a valid Racket version, since it is also the
# Rhombus packages' version, and that the packages agree: each declares it as its own version,
# and requires it of the other coop packages it depends on. With --tag, also checks that a
# release's tag is v<version>, or v<version>-<suffix> for a prerelease (e.g., v0.2-rc1). With
# --print, only prints the version; with --valid, only checks that <version> is a valid one.
#
# Usage: check-version.sh [--print | --tag <tag> | --valid <version>]
set -euo pipefail

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
usage="usage: check-version.sh [--print | --tag <tag> | --valid <version>]"

# Racket's version syntax (version/utils's valid-version?), less the fourth part that Racket's
# own development builds use: <major>.<minor>, or <major>.<minor>.<patch>, where <minor> is at
# most 99 and <patch> is from 1 to 999, without leading zeros. The package system treats a
# package with an invalid version as having version 0.0, and rejects an invalid #:version.
valid_version() {
  [[ "$1" =~ ^(0|[1-9][0-9]*)\.(0|[1-9][0-9]?)(\.[1-9][0-9]{0,2})?$ ]]
}

tag=
case "${1:-}" in
  --print | "") ;;
  --tag) tag=${2:?--tag needs a tag} ;;
  --valid)
    if valid_version "${2:?--valid needs a version}"; then exit 0; fi
    echo "'$2' isn't a valid Racket version: <major>.<minor> or <major>.<minor>.<patch>," \
      "with <minor> at most 99, <patch> from 1 to 999, and no leading zeros" >&2
    exit 1
    ;;
  *) echo "$usage" >&2; exit 1 ;;
esac

version=$(sed -n 's/^project(coop VERSION \([^ ]*\) .*/\1/p' "$repo/CMakeLists.txt")
if ! valid_version "$version"; then
  echo "coop's version in CMakeLists.txt, '$version', isn't a valid Racket version" >&2
  exit 1
fi
if [[ "${1:-}" == --print ]]; then
  echo "$version"
  exit 0
fi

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
# A suffix makes the release a prerelease, which the package catalog never serves (it follows
# releases/latest), so the packages in it needn't have a version of their own.
suffix=${tag#"v$version-"}
if [[ -n "$tag" && "$tag" != "v$version" ]] \
  && ! [[ "$suffix" != "$tag" && "$suffix" =~ ^[0-9A-Za-z][0-9A-Za-z.-]*$ ]]; then
  echo "the tag $tag doesn't match coop's version, $version (v$version, or" \
    "v$version-<suffix> for a prerelease)" >&2
  status=1
fi
[[ "$status" == 0 ]] && echo "coop $version"
exit "$status"
