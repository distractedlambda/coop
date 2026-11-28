# CMake toolchain for fully static Linux executables against musl, built with the host's clang and
# lld and a sysroot made by scripts/make-musl-sysroot.sh. Used for LLVM (by scripts/build-llvm.sh)
# and for coop (by the `release` preset on Linux).
#
# The sysroot comes from the COOP_MUSL_SYSROOT cache variable, else the environment variable of the
# same name, else .llvm/musl-sysroot in this repository.
#
# CMAKE_SYSTEM_NAME is deliberately left unset: the host and target are the same kind of machine,
# and CMake treating this as a cross build would make LLVM build its native tablegen with the
# default compiler instead of with clang.

if(NOT COOP_MUSL_SYSROOT)
  if(DEFINED ENV{COOP_MUSL_SYSROOT})
    set(COOP_MUSL_SYSROOT "$ENV{COOP_MUSL_SYSROOT}")
  else()
    get_filename_component(COOP_MUSL_SYSROOT "${CMAKE_CURRENT_LIST_DIR}/../.llvm/musl-sysroot" ABSOLUTE)
  endif()
endif()
if(NOT EXISTS "${COOP_MUSL_SYSROOT}/usr/include/stdlib.h")
  message(FATAL_ERROR
    "No musl sysroot at ${COOP_MUSL_SYSROOT}; make one with scripts/make-musl-sysroot.sh")
endif()
list(APPEND CMAKE_TRY_COMPILE_PLATFORM_VARIABLES COOP_MUSL_SYSROOT)

set(COOP_MUSL_TRIPLE "${CMAKE_HOST_SYSTEM_PROCESSOR}-alpine-linux-musl")

if(NOT DEFINED CMAKE_C_COMPILER AND NOT DEFINED ENV{CC})
  set(CMAKE_C_COMPILER clang)
endif()
if(NOT DEFINED CMAKE_CXX_COMPILER AND NOT DEFINED ENV{CXX})
  set(CMAKE_CXX_COMPILER clang++)
endif()
set(CMAKE_C_COMPILER_TARGET "${COOP_MUSL_TRIPLE}")
set(CMAKE_CXX_COMPILER_TARGET "${COOP_MUSL_TRIPLE}")
set(CMAKE_ASM_COMPILER_TARGET "${COOP_MUSL_TRIPLE}")
set(CMAKE_SYSROOT "${COOP_MUSL_SYSROOT}")

# Everything links fully statically with lld (which also does the LTO links).
set(CMAKE_EXE_LINKER_FLAGS_INIT "-static -fuse-ld=lld")
set(CMAKE_SHARED_LINKER_FLAGS_INIT "-fuse-ld=lld")
set(CMAKE_MODULE_LINKER_FLAGS_INIT "-fuse-ld=lld")

# Look for libraries and headers only in the sysroot, but for programs only on the host.
set(CMAKE_FIND_ROOT_PATH_MODE_PROGRAM NEVER)
set(CMAKE_FIND_ROOT_PATH_MODE_LIBRARY ONLY)
set(CMAKE_FIND_ROOT_PATH_MODE_INCLUDE ONLY)
set(CMAKE_FIND_ROOT_PATH_MODE_PACKAGE BOTH)
