# shellcheck shell=bash disable=SC2154,SC2034  # (sourced: uses $work_dir, sets llvm_project_src)
# Download helpers for the scripts that build coop's dependencies (build-llvm.sh and
# make-macos-sdk.sh), which source this file. They use the caller's $work_dir: downloads go to
# $work_dir/downloads, and extracted sources to $work_dir/src.

# Checks a file's SHA-256 by comparing digests, since `-c` takes different options in GNU's
# sha256sum and in the BSD sha256sum of recent macOS versions. Prefers Perl's shasum (macOS always
# has it), which prints the same thing everywhere.
check_sha256() {
  [[ -f "$2" ]] || return 1
  local digest
  if command -v shasum >/dev/null; then
    digest=$(shasum -a 256 "$2")
  else
    digest=$(sha256sum "$2")
  fi
  [[ "${digest%% *}" == "$1" ]]
}

# Downloads a file to $work_dir/downloads unless a copy with the right SHA-256 is already there.
fetch() {
  local url=$1 file=$2 sha=$3
  mkdir -p "$work_dir/downloads"
  if ! check_sha256 "$sha" "$work_dir/downloads/$file" 2>/dev/null; then
    echo "downloading $url"
    curl -fsSL -o "$work_dir/downloads/$file.part" "$url"
    check_sha256 "$sha" "$work_dir/downloads/$file.part" ||
      { echo "SHA-256 mismatch for $url" >&2; exit 1; }
    mv "$work_dir/downloads/$file.part" "$work_dir/downloads/$file"
  fi
}

# Extracts a downloaded archive into $work_dir/src, unless that was already done. Further
# arguments name the members to extract (paths inside the archive), for extracting only part of
# it; the marker file doesn't record them, so always ask for the same ones.
extract() {
  local file=$1 dir=$2
  shift 2
  if [[ ! -e "$work_dir/src/$dir/.coop-extracted" ]]; then
    rm -rf "${work_dir:?}/src/$dir"
    mkdir -p "$work_dir/src"
    tar -xf "$work_dir/downloads/$file" -C "$work_dir/src" "$@"
    touch "$work_dir/src/$dir/.coop-extracted"
  fi
}

# Downloads and extracts the pinned LLVM source release (LLVM_VERSION and LLVM_SHA256, from
# versions.sh), and sets llvm_project_src to its top directory.
fetch_llvm_source() {
  local tarball="llvm-project-$LLVM_VERSION.src.tar.xz"
  fetch "https://github.com/llvm/llvm-project/releases/download/llvmorg-$LLVM_VERSION/$tarball" \
    "$tarball" "$LLVM_SHA256"
  extract "$tarball" "llvm-project-$LLVM_VERSION.src"
  llvm_project_src="$work_dir/src/llvm-project-$LLVM_VERSION.src"
}
