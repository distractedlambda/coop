#!/usr/bin/env bash
# Creates a draft GitHub release for a tag from the files in <dir> (CI's archives and Racket
# packages, and the catalog archive that catalog-archive.sh makes of the latter), plus a
# SHA256SUMS file for them, for a maintainer to check and publish (see
# docs/releasing.md). A tag v<version>-<suffix> makes a prerelease, which the package catalog
# doesn't see. Needs gh, with a token (GH_TOKEN) that may write the repository's contents.
#
# Usage: release.sh <tag> <dir>
set -euo pipefail

tag=${1:?usage: release.sh <tag> <dir>}
dir=${2:?usage: release.sh <tag> <dir>}
repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)

"$repo/scripts/ci/check-version.sh" --tag "$tag"
name=${tag#v}
prerelease=
[[ "$name" == "$("$repo/scripts/ci/check-version.sh" --print)" ]] || prerelease=1
cd "$dir"
rm -f SHA256SUMS
files=(*)
# Every archive the CI run makes: 12 of coop's, 6 binary and 3 source packages (each with its
# .CHECKSUM), and the catalog archive.
expected=$((12 + 2 * (6 + 3) + 1))
if [[ "${#files[@]}" != "$expected" ]]; then
  echo "expected $expected files, found ${#files[@]}:" "${files[@]}" >&2
  exit 1
fi
catalog=coop-catalog-$name.tar
[[ -f "$catalog" ]] || { echo "missing $catalog" >&2; exit 1; }
if command -v sha256sum >/dev/null; then sha256sum "${files[@]}" > SHA256SUMS; else shasum -a 256 "${files[@]}" > SHA256SUMS; fi

notes=$(mktemp)
trap 'rm -f "$notes"' EXIT
cat > "$notes" <<END
coop $name.

- \`coop-<arch>-<os>.tar.xz\` holds the \`coop\` executable, and \`coop-hardened-<arch>-<os>.tar.xz\`
  \`coop-hardened\`, which has LLVM's assertions and trapping UBSan. The \`-debug\` archives hold
  their debug info; extract them in the same directory as the executable.
- The \`.zip\` files are the Rhombus library's packages, which the package catalog serves from the
  latest release: \`raco pkg install coop-lib\` (or \`coop\`, with the documentation), and
  \`coop-hardened\` for the hardened executable.
- \`$catalog\` holds a local package catalog with all of those packages, for trying
  them without the package catalog; see its \`README.txt\`.
- \`coop -licenses\` prints the licenses of coop and of the software it contains.
- \`SHA256SUMS\` has the SHA-256 of every file.
END
if [[ -n "$prerelease" ]]; then
  cat >> "$notes" <<END

This is a prerelease: the package catalog doesn't serve its packages.
END
fi
gh release create "$tag" --draft ${prerelease:+--prerelease} --verify-tag --title "coop $name" \
  --notes-file "$notes" "${files[@]}" SHA256SUMS
