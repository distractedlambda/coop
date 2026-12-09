# CMake toolchain for AArch64 macOS executables, cross-compiled from Linux with the host's clang,
# lld (as ld64.lld), and LLVM's binutils against an SDK made by scripts/make-macos-sdk.sh: Zig's
# macOS headers and libSystem stub, plus a static libc++ built from the pinned LLVM. Used for
# libc++ and LLVM (by scripts/build-llvm.sh --os macos) and for coop (by the `*-macos` presets).
#
# The SDK comes from the COOP_MACOS_SDK cache variable, else the environment variable of the same
# name, else .llvm/macos-sdk in this repository. The deployment target is
# CMAKE_OSX_DEPLOYMENT_TARGET, else MACOSX_DEPLOYMENT_TARGET, else 13.0.

if(NOT COOP_MACOS_SDK)
  if(DEFINED ENV{COOP_MACOS_SDK})
    set(COOP_MACOS_SDK "$ENV{COOP_MACOS_SDK}")
  else()
    get_filename_component(COOP_MACOS_SDK "${CMAKE_CURRENT_LIST_DIR}/../.llvm/macos-sdk" ABSOLUTE)
  endif()
endif()
if(NOT EXISTS "${COOP_MACOS_SDK}/usr/lib/libSystem.tbd")
  message(FATAL_ERROR "No macOS SDK at ${COOP_MACOS_SDK}; make one with scripts/make-macos-sdk.sh")
endif()
list(APPEND CMAKE_TRY_COMPILE_PLATFORM_VARIABLES COOP_MACOS_SDK)

set(CMAKE_SYSTEM_NAME Darwin)
set(CMAKE_SYSTEM_PROCESSOR arm64)
set(CMAKE_OSX_ARCHITECTURES arm64)
set(CMAKE_OSX_SYSROOT "${COOP_MACOS_SDK}")
if(NOT CMAKE_OSX_DEPLOYMENT_TARGET)
  if(DEFINED ENV{MACOSX_DEPLOYMENT_TARGET})
    set(CMAKE_OSX_DEPLOYMENT_TARGET "$ENV{MACOSX_DEPLOYMENT_TARGET}")
  else()
    set(CMAKE_OSX_DEPLOYMENT_TARGET 13.0)
  endif()
endif()
set(COOP_MACOS_TRIPLE "arm64-apple-macos${CMAKE_OSX_DEPLOYMENT_TARGET}")

if(NOT DEFINED CMAKE_C_COMPILER AND NOT DEFINED ENV{CC})
  set(CMAKE_C_COMPILER clang)
endif()
if(NOT DEFINED CMAKE_CXX_COMPILER AND NOT DEFINED ENV{CXX})
  set(CMAKE_CXX_COMPILER clang++)
endif()
set(CMAKE_C_COMPILER_TARGET "${COOP_MACOS_TRIPLE}")
set(CMAKE_CXX_COMPILER_TARGET "${COOP_MACOS_TRIPLE}")
set(CMAKE_ASM_COMPILER_TARGET "${COOP_MACOS_TRIPLE}")

# LLVM's tools for everything Xcode would otherwise provide.
find_program(CMAKE_AR NAMES llvm-ar REQUIRED)
find_program(CMAKE_RANLIB NAMES llvm-ranlib REQUIRED)
find_program(CMAKE_LIBTOOL NAMES llvm-libtool-darwin REQUIRED)
find_program(CMAKE_INSTALL_NAME_TOOL NAMES llvm-install-name-tool REQUIRED)
find_program(CMAKE_STRIP NAMES llvm-strip REQUIRED)
find_program(CMAKE_DSYMUTIL NAMES dsymutil REQUIRED)

# The SDK's libc++ (the toolchain's own libc++ headers, if it has any, would win otherwise), and
# lld for every link. build-llvm.sh sets CMAKE_CXX_FLAGS, which replaces these, so it passes the
# same flags itself.
set(CMAKE_CXX_FLAGS_INIT "-nostdinc++ -isystem ${COOP_MACOS_SDK}/usr/include/c++/v1")
set(CMAKE_EXE_LINKER_FLAGS_INIT "-fuse-ld=lld")
set(CMAKE_SHARED_LINKER_FLAGS_INIT "-fuse-ld=lld")
set(CMAKE_MODULE_LINKER_FLAGS_INIT "-fuse-ld=lld")

# Look for libraries and headers only in the SDK, but for programs only on the host.
set(CMAKE_FIND_ROOT_PATH "${COOP_MACOS_SDK}")
set(CMAKE_FIND_ROOT_PATH_MODE_PROGRAM NEVER)
set(CMAKE_FIND_ROOT_PATH_MODE_LIBRARY ONLY)
set(CMAKE_FIND_ROOT_PATH_MODE_INCLUDE ONLY)
set(CMAKE_FIND_ROOT_PATH_MODE_PACKAGE BOTH)
