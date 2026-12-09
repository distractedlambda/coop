#!/usr/bin/env bash
# Installs what scripts/build-llvm.sh and coop's build need on a CI runner, or in a container set
# up like one.
#
# - Linux (Debian or Ubuntu): clang, lld, and LLVM's binutils from apt.llvm.org, in the major
#   version CI_CLANG_MAJOR from versions.sh, with compiler-rt's UBSan runtime; plus CMake, Ninja,
#   Python, xz, and a GCC installation (for glibc builds' C++ standard library). The same clang,
#   lld (as ld64.lld), and binutils cross-compile for macOS. Runs apt-get through sudo unless it
#   runs as root.
# - macOS: Ninja, from Homebrew, if it's missing; Xcode supplies the compiler and linker.
#
# On GitHub Actions, it puts the toolchain first on PATH for the job's later steps.
#
# Usage: install-toolchain.sh
set -euo pipefail

if [[ $# -gt 0 ]]; then
  echo "usage: install-toolchain.sh" >&2
  exit 1
fi

script_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
source "$script_dir/../versions.sh"

case "$(uname -s)" in
  Linux)
    sudo=
    [[ "$(id -u)" == 0 ]] || sudo=sudo
    export DEBIAN_FRONTEND=noninteractive
    $sudo apt-get update -q
    $sudo apt-get install -y -q --no-install-recommends \
      ca-certificates curl cmake ninja-build python3 xz-utils g++
    # shellcheck source=/dev/null
    codename=$(source /etc/os-release && echo "$VERSION_CODENAME")
    keyring=/etc/apt/keyrings/apt.llvm.org.asc
    $sudo install -d -m 755 /etc/apt/keyrings
    curl -fsSL https://apt.llvm.org/llvm-snapshot.gpg.key | $sudo tee "$keyring" >/dev/null
    echo "deb [signed-by=$keyring] https://apt.llvm.org/$codename/" \
      "llvm-toolchain-$codename-$CI_CLANG_MAJOR main" |
      $sudo tee /etc/apt/sources.list.d/apt.llvm.org.list >/dev/null
    $sudo apt-get update -q
    v=$CI_CLANG_MAJOR
    $sudo apt-get install -y -q --no-install-recommends \
      "clang-$v" "lld-$v" "llvm-$v" "libclang-rt-$v-dev"
    # Unversioned names (clang, ld.lld, llvm-ar, ...), ahead of any other clang on the runner.
    bin_dir=/usr/lib/llvm-$v/bin
    export PATH="$bin_dir:$PATH"
    if [[ -n "${GITHUB_PATH:-}" ]]; then
      echo "$bin_dir" >> "$GITHUB_PATH"
    else
      echo "put $bin_dir first on PATH to use this toolchain"
    fi
    # What the builds use besides clang, including cmake/macos-toolchain.cmake's tools.
    for tool in ld.lld ld64.lld llvm-ar llvm-ranlib llvm-objcopy llvm-readelf llvm-dwarfdump \
        llvm-libtool-darwin llvm-install-name-tool llvm-strip llvm-otool dsymutil; do
      [[ -x "$bin_dir/$tool" ]] || { echo "the toolchain has no $tool" >&2; exit 1; }
    done
    ;;
  Darwin)
    command -v ninja >/dev/null || brew install ninja
    ;;
  *)
    echo "unsupported OS: $(uname -s)" >&2
    exit 1
    ;;
esac

clang --version
cmake --version | head -n 1
echo "ninja $(ninja --version)"
