#!/usr/bin/env bash
# Assembles an SDK for cross-compiling AArch64 macOS executables on Linux with the host's clang
# and lld (see cmake/macos-toolchain.cmake). Apple's own SDK may only be used on Apple hardware,
# so it is made of:
#
# - Zig's copies of the macOS SDK's C headers (lib/libc/include/any-darwin-any) and its stub of
#   libSystem (lib/libc/darwin/libSystem.tbd, the text-based description of the library's exports
#   that the linker needs), from the pinned Zig source release;
# - an SDKSettings.json for clang, naming the SDK version that Zig's headers come from, which
#   ends up in executables' LC_BUILD_VERSION;
# - libc++ and libc++abi from the pinned LLVM release, as one static library (usr/lib/libc++.a)
#   with its headers (usr/include/c++/v1), for the deployment target (MACOSX_DEPLOYMENT_TARGET,
#   default 13.0): Zig's files have no C++ library, which Zig itself builds from source the same
#   way.
#
# Usage: make-macos-sdk.sh --out DIR [--work-dir DIR] [--jobs N]
#   --work-dir DIR  directory for downloads, sources, and build trees (default: .llvm)
#   --jobs N        parallel build jobs (default: all CPUs)
#
# CC and CXX choose the compiler (default: clang and clang++); ld64.lld, llvm-ar, llvm-ranlib,
# llvm-libtool-darwin, llvm-install-name-tool, llvm-strip, and dsymutil must be on PATH.
set -euo pipefail

script_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
repo_dir=$(dirname "$script_dir")
source "$script_dir/versions.sh"
source "$script_dir/fetch.sh"

out=
work_dir="$repo_dir/.llvm"
jobs=

usage() {
  sed -n '2,21p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
  exit "${1:-0}"
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --out) out=$2; shift 2 ;;
    --work-dir) work_dir=$2; shift 2 ;;
    --jobs) jobs=$2; shift 2 ;;
    -h|--help) usage ;;
    *) echo "unknown argument: $1" >&2; usage 1 ;;
  esac
done
[[ -n "$out" ]] || { echo "--out is required" >&2; usage 1; }
[[ "$(uname -s)" == Linux ]] || { echo "macOS SDKs are made only on Linux" >&2; exit 1; }
jobs=${jobs:-$(nproc)}
deployment_target=${MACOSX_DEPLOYMENT_TARGET:-13.0}
export CC=${CC:-clang}
export CXX=${CXX:-clang++}

mkdir -p "$work_dir"
work_dir=$(cd "$work_dir" && pwd)

zig_tarball="zig-$ZIG_VERSION.tar.xz"
zig_dir="zig-$ZIG_VERSION"
fetch "https://ziglang.org/download/$ZIG_VERSION/$zig_tarball" "$zig_tarball" "$ZIG_SHA256"
extract "$zig_tarball" "$zig_dir" \
  "$zig_dir/LICENSE" "$zig_dir/lib/libc/darwin" "$zig_dir/lib/libc/include/any-darwin-any"
zig_src="$work_dir/src/$zig_dir"
fetch_llvm_source

rm -rf "$out"
mkdir -p "$out/usr/include" "$out/usr/lib"
out=$(cd "$out" && pwd)
cp -R "$zig_src/lib/libc/include/any-darwin-any/." "$out/usr/include/"
cp "$zig_src/lib/libc/darwin/libSystem.tbd" "$out/usr/lib/"
# Apple's SDK has these other names for libSystem, which build systems link explicitly (LLVM's
# CMake looks for pthread_create in -lpthread and -lc, and turns off its RWMutex without it).
for lib in System.B c dbm dl info m poll proc pthread rpcsvc; do
  ln -s libSystem.tbd "$out/usr/lib/lib$lib.tbd"
done

# Zig's SDKSettings.json only has the version; clang also needs the platform and the maximum
# deployment target, and ignores the file (with a warning) without them.
sdk_version=$(sed -n 's/.*"Version": *"\([0-9.]*\)".*/\1/p' \
  "$zig_src/lib/libc/darwin/SDKSettings.json")
[[ -n "$sdk_version" ]] || { echo "can't find the version in Zig's SDKSettings.json" >&2; exit 1; }
cat > "$out/SDKSettings.json" <<EOF
{
  "CanonicalName": "macosx$sdk_version",
  "DisplayName": "macOS $sdk_version",
  "Version": "$sdk_version",
  "MaximumDeploymentTarget": "$sdk_version.99",
  "SupportedTargets": {
    "macosx": {
      "Archs": ["arm64", "x86_64"],
      "LLVMTargetTripleVendor": "apple",
      "LLVMTargetTripleSys": "macos"
    }
  }
}
EOF

# libc++ with libc++abi merged into it, so that clang's -lc++ links both; it unwinds with the
# system's libunwind (part of libSystem). CMAKE_CXX_COMPILER_WORKS skips CMake's check of the
# compiler, which links a C++ program and so would need the library that this builds; the
# runtimes' own checks add -nostdlib++ first.
build_dir="$work_dir/build-macos-libcxx"
rm -rf "$build_dir"
cmake -S "$llvm_project_src/runtimes" -B "$build_dir" -G Ninja \
  -DCMAKE_TOOLCHAIN_FILE="$repo_dir/cmake/macos-toolchain.cmake" \
  -DCOOP_MACOS_SDK="$out" \
  -DCMAKE_OSX_DEPLOYMENT_TARGET="$deployment_target" \
  -DCMAKE_CXX_COMPILER_WORKS=ON \
  -DCMAKE_BUILD_TYPE=Release \
  "-DCMAKE_C_FLAGS_RELEASE=-O2 -DNDEBUG" \
  "-DCMAKE_CXX_FLAGS_RELEASE=-O2 -DNDEBUG" \
  -DCMAKE_INSTALL_PREFIX="$out/usr" \
  -DLLVM_ENABLE_RUNTIMES="libcxx;libcxxabi" \
  -DLLVM_INCLUDE_TESTS=OFF \
  -DLIBCXX_ENABLE_SHARED=OFF \
  -DLIBCXX_ENABLE_STATIC_ABI_LIBRARY=ON \
  -DLIBCXX_INCLUDE_TESTS=OFF \
  -DLIBCXX_INCLUDE_BENCHMARKS=OFF \
  -DLIBCXX_INSTALL_MODULES=OFF \
  -DLIBCXXABI_ENABLE_SHARED=OFF \
  -DLIBCXXABI_USE_LLVM_UNWINDER=OFF \
  -DLIBCXXABI_INCLUDE_TESTS=OFF
cmake --build "$build_dir" -j "$jobs"
cmake --install "$build_dir"
rm -rf "$build_dir"
# Only libc++.a is needed (it has libc++abi's objects too), and nothing should link the others by
# accident.
rm -f "$out/usr/lib/libc++abi.a" "$out/usr/lib/libc++experimental.a"

# Record what went into the SDK.
{
  echo "zig $ZIG_VERSION"
  echo "version $sdk_version"
  echo "llvm $LLVM_VERSION"
  echo "deployment-target $deployment_target"
  echo "compiler $("$CXX" --version | head -n 1)"
} > "$out/coop-sdk.txt"
echo "macOS SDK ready in $out"
