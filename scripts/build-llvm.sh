#!/usr/bin/env bash
# Builds and installs the LLVM prefix of one of coop's build configurations (libraries, headers,
# and CMake package files only); for musl builds, the prefix also gets mimalloc.
#
# Usage: build-llvm.sh --config test|release|hardened [options]
#   --os linux|macos    the OS to build for (default: the host's); macos on Linux cross-compiles
#                       release or hardened for AArch64 macOS
#   --prefix DIR        install prefix (default: .llvm/<config>, .llvm/<config>-glibc for a
#                       glibc build of release or hardened, or .llvm/<config>-macos for a cross
#                       build)
#   --libc glibc|musl   C library of a Linux release or hardened build (default: musl); test
#                       builds and macOS builds always use the system's
#   --musl-sysroot DIR  sysroot of musl builds (default: .llvm/musl-sysroot, made with
#                       make-musl-sysroot.sh if it doesn't exist)
#   --macos-sdk DIR     SDK of cross builds for macOS (default: .llvm/macos-sdk, made with
#                       make-macos-sdk.sh if it doesn't exist)
#   --work-dir DIR      directory for downloads, sources, and build trees (default: .llvm)
#   --jobs N            parallel build jobs (default: all CPUs)
#   --keep-build        keep the build tree after installing
#
# CC and CXX choose the compiler (default: clang and clang++). On Linux, lld, llvm-ar, and
# llvm-ranlib must be on PATH, from an LLVM that can read the compiler's bitcode, and so must the
# tools that cmake/macos-toolchain.cmake names for cross builds.
set -euo pipefail

script_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
repo_dir=$(dirname "$script_dir")
source "$script_dir/versions.sh"
source "$script_dir/fetch.sh"

config=
target_os=
prefix=
libc=
musl_sysroot=
macos_sdk=
work_dir="$repo_dir/.llvm"
jobs=
keep_build=0

usage() {
  sed -n '2,24p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
  exit "${1:-0}"
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --config) config=$2; shift 2 ;;
    --os) target_os=$2; shift 2 ;;
    --prefix) prefix=$2; shift 2 ;;
    --libc) libc=$2; shift 2 ;;
    --musl-sysroot) musl_sysroot=$2; shift 2 ;;
    --macos-sdk) macos_sdk=$2; shift 2 ;;
    --work-dir) work_dir=$2; shift 2 ;;
    --jobs) jobs=$2; shift 2 ;;
    --keep-build) keep_build=1; shift ;;
    -h|--help) usage ;;
    *) echo "unknown argument: $1" >&2; usage 1 ;;
  esac
done

os=$(uname -s)
arch=$(uname -m)
case "$config" in
  test|release|hardened) ;;
  *) echo "--config must be test, release, or hardened" >&2; usage 1 ;;
esac
cross=false
case "$os-${target_os:-}" in
  Linux-|Linux-linux|Darwin-|Darwin-macos) ;;
  Linux-macos)
    cross=true
    [[ "$config" != test ]] || {
      echo "the test config can't be cross-compiled for macOS (it needs the UBSan runtime)" >&2
      exit 1
    }
    [[ -z "$libc" ]] || { echo "--libc applies only to Linux" >&2; exit 1; }
    ;;
  *) echo "can't build for ${target_os} on $os" >&2; exit 1 ;;
esac
if [[ "$cross" == true ]]; then
  libc=system
elif [[ "$os" == Linux ]]; then
  if [[ -z "$libc" ]]; then
    if [[ "$config" == test ]]; then libc=glibc; else libc=musl; fi
  fi
  case "$libc" in
    glibc) ;;
    musl)
      [[ "$config" != test ]] || {
        echo "the test config can't use musl (it needs the UBSan runtime)" >&2
        exit 1
      } ;;
    *) echo "--libc must be glibc or musl" >&2; exit 1 ;;
  esac
else
  [[ -z "$libc" ]] || { echo "--libc applies only to Linux" >&2; exit 1; }
  libc=system
fi

name=$config
[[ "$config" != test && "$libc" == glibc ]] && name=$config-glibc
[[ "$cross" == false ]] || name=$config-macos
mkdir -p "$work_dir"
work_dir=$(cd "$work_dir" && pwd)
prefix=${prefix:-$work_dir/$name}
mkdir -p "$(dirname "$prefix")"
prefix="$(cd "$(dirname "$prefix")" && pwd)/$(basename "$prefix")"
# The prefix is replaced wholesale, so refuse to clobber anything this script didn't make.
if [[ -d "$prefix" && -n "$(ls -A "$prefix")" && ! -e "$prefix/coop-prefix.txt" ]]; then
  echo "$prefix exists and wasn't made by this script; refusing to replace it" >&2
  exit 1
fi
if [[ -z "$jobs" ]]; then
  if [[ "$os" == Darwin ]]; then jobs=$(sysctl -n hw.ncpu); else jobs=$(nproc); fi
fi
export CC=${CC:-clang}
export CXX=${CXX:-clang++}

if [[ "$libc" == musl ]]; then
  musl_sysroot=${musl_sysroot:-$work_dir/musl-sysroot}
  if [[ ! -e "$musl_sysroot/usr/include/stdlib.h" ]]; then
    "$script_dir/make-musl-sysroot.sh" --out "$musl_sysroot" --work-dir "$work_dir"
  fi
  musl_sysroot=$(cd "$musl_sysroot" && pwd)
fi
if [[ "$cross" == true ]]; then
  macos_sdk=${macos_sdk:-$work_dir/macos-sdk}
  if [[ ! -e "$macos_sdk/coop-sdk.txt" ]]; then
    "$script_dir/make-macos-sdk.sh" --out "$macos_sdk" --work-dir "$work_dir" --jobs "$jobs"
  fi
  macos_sdk=$(cd "$macos_sdk" && pwd)
fi

fetch_llvm_source
llvm_src="$llvm_project_src/llvm"

# UBSan flags shared with coop's own CMakeLists.txt. LLVM's UBSan ignores `vptr` and `function`
# (the former can't work without RTTI), so coop's does too.
ignorelist="$repo_dir/cmake/ubsan-ignorelist.txt"
ubsan="-fsanitize=undefined -fno-sanitize=vptr,function -fsanitize-ignorelist=$ignorelist"

cmake_args=(
  -G Ninja
  -DCMAKE_INSTALL_PREFIX="$prefix"
  -DLLVM_TARGETS_TO_BUILD=all
  -DLLVM_ENABLE_PROJECTS=
  -DLLVM_ENABLE_RUNTIMES=
  # Without this, tools/ still yields libLTO, libRemarks, and fuzzers, some of which link all of
  # LLVM (with LTO, too, in release builds).
  -DLLVM_INCLUDE_TOOLS=OFF
  -DLLVM_BUILD_UTILS=OFF
  -DLLVM_INCLUDE_TESTS=OFF
  -DLLVM_INCLUDE_EXAMPLES=OFF
  -DLLVM_INCLUDE_BENCHMARKS=OFF
  -DLLVM_INCLUDE_DOCS=OFF
  -DLLVM_ENABLE_BINDINGS=OFF
  -DLLVM_OPTIMIZED_TABLEGEN=ON
  -DLLVM_ENABLE_ZLIB=OFF
  -DLLVM_ENABLE_ZSTD=OFF
  -DLLVM_ENABLE_LIBXML2=OFF
  -DLLVM_ENABLE_LIBEDIT=OFF
  -DLLVM_ENABLE_LIBPFM=OFF
  -DLLVM_ENABLE_CURL=OFF
  -DLLVM_ENABLE_HTTPLIB=OFF
  -DLLVM_ENABLE_FFI=OFF
  -DLLVM_ENABLE_Z3_SOLVER=OFF
)

# Every config is -O2 (LLVM takes NDEBUG back out when assertions are on).
cmake_args+=(
  -DCMAKE_BUILD_TYPE=Release
  "-DCMAKE_C_FLAGS_RELEASE=-O2 -DNDEBUG"
  "-DCMAKE_CXX_FLAGS_RELEASE=-O2 -DNDEBUG"
)
case "$config" in
  test)
    cmake_args+=(
      -DLLVM_ENABLE_ASSERTIONS=ON
      # Adds -gline-tables-only and -fno-omit-frame-pointer, too.
      -DLLVM_USE_SANITIZER=Undefined
      -DLLVM_UBSAN_FLAGS="$ubsan -fno-sanitize-recover=all"
    )
    ;;
  release|hardened)
    flags="-gline-tables-only"
    if [[ "$config" == hardened ]]; then
      flags="$flags $ubsan -fsanitize-trap=undefined"
      cmake_args+=(-DLLVM_ENABLE_ASSERTIONS=ON)
    else
      cmake_args+=(-DLLVM_ENABLE_ASSERTIONS=OFF)
    fi
    cxx_flags=$flags
    # These replace the flags that cmake/macos-toolchain.cmake sets for C++.
    [[ "$cross" == false ]] ||
      cxx_flags="$cxx_flags -nostdinc++ -isystem $macos_sdk/usr/include/c++/v1"
    cmake_args+=(
      -DCMAKE_C_FLAGS="$flags"
      -DCMAKE_CXX_FLAGS="$cxx_flags"
      # Full LTO would need a ~20 GB link; see docs/building.md.
      -DLLVM_ENABLE_LTO=Thin
    )
    ;;
esac

case "$os-$cross" in
  Linux-false)
    cmake_args+=(
      -DLLVM_USE_LINKER=lld
      -DCMAKE_AR="$(command -v llvm-ar)"
      -DCMAKE_RANLIB="$(command -v llvm-ranlib)"
      # Clients see this triple as the default target; keep it the same for glibc and musl.
      -DLLVM_DEFAULT_TARGET_TRIPLE="$arch-unknown-linux-gnu"
    )
    if [[ "$libc" == musl ]]; then
      cmake_args+=(
        -DCMAKE_TOOLCHAIN_FILE="$repo_dir/cmake/musl-toolchain.cmake"
        -DCOOP_MUSL_SYSROOT="$musl_sysroot"
        -DLLVM_HOST_TRIPLE="$arch-unknown-linux-musl"
      )
    fi
    ;;
  Linux-true)
    cmake_args+=(
      -DCMAKE_TOOLCHAIN_FILE="$repo_dir/cmake/macos-toolchain.cmake"
      -DCOOP_MACOS_SDK="$macos_sdk"
      -DCMAKE_OSX_DEPLOYMENT_TARGET="${MACOSX_DEPLOYMENT_TARGET:-13.0}"
      # A native build's triples come from config.guess (e.g., arm64-apple-darwin24.6.0), but
      # LLVM replaces the Darwin version with the running kernel's anyway.
      -DLLVM_HOST_TRIPLE=arm64-apple-darwin
      -DLLVM_DEFAULT_TARGET_TRIPLE=arm64-apple-darwin
      # The native build of tablegen, which runs on the host, would use the default compiler.
      "-DCROSS_TOOLCHAIN_FLAGS_NATIVE=-DCMAKE_C_COMPILER=$CC;-DCMAKE_CXX_COMPILER=$CXX"
    )
    ;;
  Darwin-false)
    cmake_args+=(-DCMAKE_OSX_DEPLOYMENT_TARGET="${MACOSX_DEPLOYMENT_TARGET:-13.0}")
    ;;
esac

build_dir="$work_dir/build-$name"
rm -rf "$build_dir"
echo "configuring LLVM $LLVM_VERSION ($name) in $build_dir"
cmake -S "$llvm_src" -B "$build_dir" "${cmake_args[@]}"
SECONDS=0
cmake --build "$build_dir" -j "$jobs"
echo "built LLVM in $SECONDS s"
rm -rf "$prefix"
cmake --install "$build_dir"
[[ "$keep_build" == 1 ]] || rm -rf "$build_dir"

if [[ "$libc" == musl ]]; then
  mimalloc_tarball="mimalloc-$MIMALLOC_VERSION.tar.gz"
  fetch "https://github.com/microsoft/mimalloc/archive/refs/tags/v$MIMALLOC_VERSION.tar.gz" \
    "$mimalloc_tarball" "$MIMALLOC_SHA256"
  extract "$mimalloc_tarball" "mimalloc-$MIMALLOC_VERSION"
  # mimalloc's smallest blocks are 8 bytes, so allocations of up to 8 bytes are only 8-byte
  # aligned. But clang assumes (and UBSan checks) that `new T[n]` is aligned to
  # __STDCPP_DEFAULT_NEW_ALIGNMENT__ (16) if sizeof(T) >= 16, even for n == 0, which made the
  # hardened coop trap in LLVM's DetectDeadLanes pass (`new VRegInfo[0]` for a function without
  # virtual registers). glibc's and musl's mallocs return 16-byte-aligned memory for every size,
  # and so does mimalloc with 16-byte smallest blocks, as in its builds for memory tagging.
  page_queue="$work_dir/src/mimalloc-$MIMALLOC_VERSION/src/alloc/page-queue.c"
  sed -i 's|^  #define MI_MIN_BLOCK_WSIZE  1$|  #define MI_MIN_BLOCK_WSIZE  2  // coop: see build-llvm.sh|' \
    "$page_queue"
  grep -q '#define MI_MIN_BLOCK_WSIZE  2  // coop' "$page_queue" ||
    { echo "can't patch mimalloc's minimal block size in $page_queue" >&2; exit 1; }
  mimalloc_build="$work_dir/build-$name-mimalloc"
  rm -rf "$mimalloc_build"
  # Plain (non-LTO) code: overriding malloc from inside an LTO unit invites trouble with the
  # optimizer's knowledge of libcalls. Baseline instruction set, for portable binaries.
  cmake -S "$work_dir/src/mimalloc-$MIMALLOC_VERSION" -B "$mimalloc_build" -G Ninja \
    -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_INSTALL_PREFIX="$prefix" \
    -DCMAKE_INSTALL_LIBDIR=lib \
    -DCMAKE_TOOLCHAIN_FILE="$repo_dir/cmake/musl-toolchain.cmake" \
    -DCOOP_MUSL_SYSROOT="$musl_sysroot" \
    -DCMAKE_AR="$(command -v llvm-ar)" \
    -DCMAKE_RANLIB="$(command -v llvm-ranlib)" \
    -DMI_LIBC_MUSL=ON \
    -DMI_OVERRIDE=ON \
    -DMI_BUILD_SHARED=OFF \
    -DMI_BUILD_STATIC=ON \
    -DMI_BUILD_OBJECT=ON \
    -DMI_BUILD_TESTS=OFF \
    -DMI_NO_OPT_ARCH=ON \
    -DMI_INSTALL_TOPLEVEL=ON
  cmake --build "$mimalloc_build" -j "$jobs"
  cmake --install "$mimalloc_build"
  [[ "$keep_build" == 1 ]] || rm -rf "$mimalloc_build"
fi

# Record what went into the prefix.
{
  echo "llvm $LLVM_VERSION"
  echo "config $config"
  echo "libc $libc"
  echo "compiler $("$CXX" --version | head -n 1)"
  if [[ "$libc" == musl ]]; then
    echo "mimalloc $MIMALLOC_VERSION"
    echo "alpine $ALPINE_VERSION"
  fi
  if [[ "$cross" == true ]]; then
    echo "os macos"
    sed 's/^/sdk-/' "$macos_sdk/coop-sdk.txt"
  fi
} > "$prefix/coop-prefix.txt"
echo "installed LLVM ($name) in $prefix"
