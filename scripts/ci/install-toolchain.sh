#!/usr/bin/env bash
# Installs what scripts/build-llvm.sh and coop's build need on a CI runner, or in a container set
# up like one.
#
# - Linux (Debian or Ubuntu): clang, lld, and LLVM's binutils from apt.llvm.org, in the major
#   version CI_CLANG_MAJOR from versions.sh, with compiler-rt's UBSan runtime; plus CMake, Ninja,
#   Python, xz, and a GCC installation (for glibc builds' C++ standard library). Runs apt-get
#   through sudo unless it runs as root.
# - macOS: Ninja, from Homebrew, if it's missing; Xcode supplies the compiler and linker.
#
# On GitHub Actions, it puts the toolchain first on PATH for the job's later steps.
#
# With --llvm-dev (Linux only), it also installs apt.llvm.org's LLVM development package, whose
# shared libLLVM the dev preset can build coop against, with -DLLVM_DIR=/usr/lib/llvm-<major>/lib/
# cmake/llvm.
#
# Usage: install-toolchain.sh [--llvm-dev]
set -euo pipefail

llvm_dev=false
case "${1:-}" in
  "") ;;
  --llvm-dev) llvm_dev=true ;;
  *)
    echo "usage: install-toolchain.sh [--llvm-dev]" >&2
    exit 1
    ;;
esac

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
    packages=("clang-$v" "lld-$v" "llvm-$v" "libclang-rt-$v-dev")
    if $llvm_dev; then
      packages+=("llvm-$v-dev")
    fi
    $sudo apt-get install -y -q --no-install-recommends "${packages[@]}"
    # Unversioned names (clang, ld.lld, llvm-ar, ...), ahead of any other clang on the runner.
    bin_dir=/usr/lib/llvm-$v/bin
    export PATH="$bin_dir:$PATH"
    if [[ -n "${GITHUB_PATH:-}" ]]; then
      echo "$bin_dir" >> "$GITHUB_PATH"
    else
      echo "put $bin_dir first on PATH to use this toolchain"
    fi
    ;;
  Darwin)
    if $llvm_dev; then
      echo "--llvm-dev is for Linux only" >&2
      exit 1
    fi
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
