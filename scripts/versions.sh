# shellcheck shell=bash disable=SC2034  # (sourced; every variable is used elsewhere)
# Pinned versions of coop's build dependencies, sourced by the scripts in this directory.
# CI keys its caches on a hash of this file, so any change here rebuilds the dependencies.

# LLVM source release (llvm-project-<version>.src.tar.xz from the GitHub release).
LLVM_VERSION=23.1.6
LLVM_SHA256=d3b86ab29cfb4445a6652e5c2642ccc75e04e38084dde3701d323320f35a31da

# mimalloc, the allocator of fully static musl builds (GitHub tag archive).
MIMALLOC_VERSION=3.7.1
MIMALLOC_SHA256=8bc9f820eaf3dad3509d7930d80c40512bc51e04989641f892ee64c46b7ab0d8

# Alpine minirootfs that seeds the musl sysroot. The C/C++ development packages installed on top
# of it come from the same Alpine branch at whatever versions it currently has.
ALPINE_VERSION=3.24.4
ALPINE_MINIROOTFS_SHA256_aarch64=4b14c18f7e90a063b61462ea1462a5732c154bf6adad594974fe6487cd98a8de
ALPINE_MINIROOTFS_SHA256_x86_64=cdaa38cb8de3537967ee5b6c9b6cd00cc962da2b018e6eea48696bb274923012

# Major version of the clang, lld, and LLVM binutils that CI installs from apt.llvm.org on Linux
# (scripts/ci/install-toolchain.sh). It must be able to read LLVM 23's bitcode, for ThinLTO.
CI_CLANG_MAJOR=23
