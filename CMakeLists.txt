cmake_minimum_required(VERSION 3.25)

# The same default as scripts/build-llvm.sh gives LLVM.
if(CMAKE_HOST_SYSTEM_NAME STREQUAL "Darwin" AND NOT DEFINED CMAKE_OSX_DEPLOYMENT_TARGET
    AND NOT DEFINED ENV{MACOSX_DEPLOYMENT_TARGET})
  set(CMAKE_OSX_DEPLOYMENT_TARGET 13.0 CACHE STRING "Minimum macOS version")
endif()

# coop's version, which is also its Rhombus packages' version, so it has to be a valid Racket
# version: <major>.<minor>, or <major>.<minor>.<patch> with <minor> at most 99 and <patch> from
# 1 to 999 (see docs/releasing.md). Change it with scripts/set-version.sh.
project(coop VERSION 0.1 LANGUAGES C CXX)

# Configurations are normally chosen with the presets in CMakePresets.json (dev, test, release,
# hardened, fuzz); see docs/building.md for what each one is for.

# Set by cmake/musl-toolchain.cmake.
if(COOP_MUSL_TRIPLE)
  set(coop_musl ON)
else()
  set(coop_musl OFF)
endif()
# Set by cmake/macos-toolchain.cmake, whose SDK has LLVM's libc++ as a static library.
if(COOP_MACOS_TRIPLE)
  set(coop_static_libcxx ON)
else()
  set(coop_static_libcxx OFF)
endif()

set(COOP_LLVM_PREFIX "" CACHE PATH
  "LLVM install prefix made by scripts/build-llvm.sh (empty: find any LLVM 23 the usual way)")
set(COOP_SANITIZE "none" CACHE STRING
  "UBSan mode: none, undefined (with the runtime, no recovery), or undefined-trap (no runtime)")
set_property(CACHE COOP_SANITIZE PROPERTY STRINGS none undefined undefined-trap)
set(COOP_LTO "off" CACHE STRING
  "LTO of coop and LLVM: off, thin, or full (the LLVM prefix must have been built to match)")
set_property(CACHE COOP_LTO PROPERTY STRINGS off thin full)
option(COOP_LINK_LLVM_DYLIB "Link against libLLVM instead of LLVM's static libraries" OFF)
option(COOP_SPLIT_DEBUG_INFO "Move coop's debug info into a separate file after linking" OFF)
option(COOP_FUZZ "Also build coop-fuzz, a libFuzzer target (clang only; see fuzz/README.md)" OFF)
option(COOP_MIMALLOC "Link mimalloc from the LLVM prefix as the process allocator (default: on for musl)"
  ${coop_musl})

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

#=== LLVM ==========================================================================================

# LLVM's package version file only accepts requests for a particular major.minor version.
if(COOP_LLVM_PREFIX)
  find_package(LLVM REQUIRED CONFIG PATHS "${COOP_LLVM_PREFIX}" NO_DEFAULT_PATH)
else()
  find_package(LLVM REQUIRED CONFIG)
endif()
if(NOT LLVM_VERSION_MAJOR EQUAL 23)
  message(FATAL_ERROR "coop needs LLVM 23, but found ${LLVM_PACKAGE_VERSION} in ${LLVM_DIR}")
endif()
message(STATUS "Using LLVM ${LLVM_PACKAGE_VERSION} from ${LLVM_DIR}")

add_library(coop_llvm INTERFACE)
target_include_directories(coop_llvm SYSTEM INTERFACE ${LLVM_INCLUDE_DIRS})
separate_arguments(llvm_definitions NATIVE_COMMAND "${LLVM_DEFINITIONS}")
target_compile_definitions(coop_llvm INTERFACE ${llvm_definitions})
if(COOP_LINK_LLVM_DYLIB)
  if(NOT TARGET LLVM)
    message(FATAL_ERROR "COOP_LINK_LLVM_DYLIB is on, but this LLVM has no libLLVM")
  endif()
  target_link_libraries(coop_llvm INTERFACE LLVM)
else()
  llvm_map_components_to_libnames(llvm_libs
    core analysis bitreader bitwriter irreader irprinter linker passes ipo target targetparser mc
    support
    AllTargetsAsmParsers AllTargetsCodeGens AllTargetsDescs AllTargetsInfos)
  target_link_libraries(coop_llvm INTERFACE ${llvm_libs})
endif()

#=== Compiler flags ================================================================================

# coop has to agree with LLVM about RTTI and exceptions (LLVM normally has neither).
add_library(coop_flags INTERFACE)
if(NOT LLVM_ENABLE_RTTI)
  target_compile_options(coop_flags INTERFACE -fno-rtti)
endif()
if(NOT LLVM_ENABLE_EH)
  target_compile_options(coop_flags INTERFACE -fno-exceptions)
endif()
target_compile_options(coop_flags INTERFACE -Wall -Wextra -Wno-unused-parameter)
if(CMAKE_SYSTEM_NAME STREQUAL "Linux")
  # Much faster than GNU ld on LLVM's archives, and needed for LTO with clang.
  target_link_options(coop_flags INTERFACE -fuse-ld=lld)
endif()

# The same UBSan flags as scripts/build-llvm.sh gives LLVM.
set(ubsan_flags
  -fsanitize=undefined -fno-sanitize=vptr,function
  "-fsanitize-ignorelist=${CMAKE_CURRENT_SOURCE_DIR}/cmake/ubsan-ignorelist.txt")
if(COOP_SANITIZE STREQUAL "undefined")
  list(APPEND ubsan_flags -fno-sanitize-recover=all -fno-omit-frame-pointer)
elseif(COOP_SANITIZE STREQUAL "undefined-trap")
  list(APPEND ubsan_flags -fsanitize-trap=undefined)
elseif(NOT COOP_SANITIZE STREQUAL "none")
  message(FATAL_ERROR "Unknown COOP_SANITIZE: ${COOP_SANITIZE}")
endif()
if(NOT COOP_SANITIZE STREQUAL "none")
  target_compile_options(coop_flags INTERFACE ${ubsan_flags})
  target_link_options(coop_flags INTERFACE ${ubsan_flags})
endif()

string(TOLOWER "${COOP_LTO}" coop_lto)
if(coop_lto STREQUAL "thin" OR coop_lto STREQUAL "full")
  target_compile_options(coop_flags INTERFACE -flto=${coop_lto})
  target_link_options(coop_flags INTERFACE -flto=${coop_lto})
  if(APPLE)
    # Keep the LTO object files around, so dsymutil can find the debug info in them (ld64 takes
    # a file for full LTO's single object and a directory for ThinLTO's).
    if(coop_lto STREQUAL "thin")
      set(coop_lto_objects "${CMAKE_CURRENT_BINARY_DIR}/coop-lto")
      file(MAKE_DIRECTORY "${coop_lto_objects}")
    else()
      set(coop_lto_objects "${CMAKE_CURRENT_BINARY_DIR}/coop-lto.o")
    endif()
    target_link_options(coop_flags INTERFACE "LINKER:-object_path_lto,${coop_lto_objects}")
  endif()
elseif(NOT coop_lto STREQUAL "off")
  message(FATAL_ERROR "Unknown COOP_LTO: ${COOP_LTO}")
endif()

#=== License notices ===============================================================================

# `coop -licenses` prints the licenses of everything linked into the executable, so that the
# executable alone carries the notices that some of them require of copies in binary form (see
# licenses/README.md). The notices are generated into a source file at configure time.
set(coop_notices
  "coop|${CMAKE_CURRENT_SOURCE_DIR}/LICENSE"
  "LLVM ${LLVM_PACKAGE_VERSION}|${CMAKE_CURRENT_SOURCE_DIR}/licenses/LLVM.txt"
  "LLVM's regular-expression library (llvm/lib/Support/reg*)|${CMAKE_CURRENT_SOURCE_DIR}/licenses/LLVM-regex.txt"
  "xxHash, in LLVM (llvm/lib/Support/xxhash.cpp)|${CMAKE_CURRENT_SOURCE_DIR}/licenses/xxHash.txt"
  "Unicode, Inc.'s software and data, in LLVM|${CMAKE_CURRENT_SOURCE_DIR}/licenses/Unicode.txt")
if(coop_musl)
  list(APPEND coop_notices "musl, the C library|${CMAKE_CURRENT_SOURCE_DIR}/licenses/musl.txt")
endif()
if(coop_static_libcxx)
  list(APPEND coop_notices
    "libc++ and libc++abi, LLVM's C++ standard library|${CMAKE_CURRENT_SOURCE_DIR}/licenses/libcxx.txt")
endif()
if(COOP_MIMALLOC)
  list(APPEND coop_notices
    "mimalloc, the memory allocator|${CMAKE_CURRENT_SOURCE_DIR}/licenses/mimalloc.txt")
endif()
set(coop_rule "================================================================================")
set(coop_notices_cpp "// Generated by CMakeLists.txt from LICENSE and licenses/; don't edit.\n")
string(APPEND coop_notices_cpp [[
#include "notices.h"

llvm::StringRef coop::licenseNotices() {
  return
]])
string(APPEND coop_notices_cpp "    R\"coop_notice(This coop executable contains the following software, "
  "under the licenses below:\n\n")
foreach(notice IN LISTS coop_notices)
  string(REPLACE "|" ";" notice "${notice}")
  list(GET notice 0 name)
  string(APPEND coop_notices_cpp "- ${name}\n")
endforeach()
string(APPEND coop_notices_cpp ")coop_notice\"\n")
foreach(notice IN LISTS coop_notices)
  string(REPLACE "|" ";" notice "${notice}")
  list(GET notice 0 name)
  list(GET notice 1 file)
  set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${file}")
  file(READ "${file}" text)
  if(text MATCHES "\\)coop_notice\"")
    message(FATAL_ERROR "${file} contains the delimiter of the raw string literal it goes into")
  endif()
  string(APPEND coop_notices_cpp
    "    R\"coop_notice(\n${coop_rule}\n${name}\n${coop_rule}\n\n${text})coop_notice\"\n")
endforeach()
string(APPEND coop_notices_cpp "    ;\n}\n")
# Written through configure_file, which leaves the file alone if it hasn't changed.
file(WRITE "${CMAKE_CURRENT_BINARY_DIR}/notices.cpp.new" "${coop_notices_cpp}")
configure_file("${CMAKE_CURRENT_BINARY_DIR}/notices.cpp.new"
  "${CMAKE_CURRENT_BINARY_DIR}/notices.cpp" COPYONLY)

#=== coop ==========================================================================================

# Everything but main.cpp, which coop-fuzz replaces.
set(coop_sources
  src/diagnostics.cpp
  src/handlers/compile.cpp
  src/handlers/info.cpp
  src/handlers/optimize.cpp
  src/handlers/targets.cpp
  src/modules.cpp
  src/optimize.cpp
  src/options.cpp
  src/protocol.cpp
  src/server.cpp
  src/target.cpp
  src/wire.cpp)

add_executable(coop ${coop_sources} src/main.cpp "${CMAKE_CURRENT_BINARY_DIR}/notices.cpp")
target_include_directories(coop PRIVATE src)
# The hardened release build is `coop-hardened`, so it can ship next to the plain one.
set(COOP_OUTPUT_NAME "coop" CACHE STRING "File name of the coop executable")
set_target_properties(coop PROPERTIES OUTPUT_NAME "${COOP_OUTPUT_NAME}")
target_link_libraries(coop PRIVATE coop_flags coop_llvm)
target_compile_definitions(coop PRIVATE COOP_VERSION="${PROJECT_VERSION}")

if(COOP_MIMALLOC)
  # Linked as a plain object file (rather than from an archive), so its malloc, free, and so on
  # take the place of the C library's.
  find_file(COOP_MIMALLOC_OBJECT mimalloc.o
    PATHS "${COOP_LLVM_PREFIX}/lib" NO_DEFAULT_PATH NO_CMAKE_FIND_ROOT_PATH)
  if(NOT COOP_MIMALLOC_OBJECT)
    message(FATAL_ERROR "COOP_MIMALLOC is on, but ${COOP_LLVM_PREFIX}/lib has no mimalloc.o")
  endif()
  target_sources(coop PRIVATE "${COOP_MIMALLOC_OBJECT}")
endif()

if(COOP_SPLIT_DEBUG_INFO)
  if(APPLE)
    # Xcode's, or LLVM's (from cmake/macos-toolchain.cmake). Both strips keep the linker's ad-hoc
    # code signature valid.
    find_program(DSYMUTIL dsymutil REQUIRED)
    if(NOT CMAKE_STRIP)
      message(FATAL_ERROR "No strip for splitting coop's debug info")
    endif()
    add_custom_command(TARGET coop POST_BUILD
      COMMAND "${DSYMUTIL}" "$<TARGET_FILE:coop>" -o "$<TARGET_FILE:coop>.dSYM"
      COMMAND "${CMAKE_STRIP}" -S "$<TARGET_FILE:coop>"
      COMMENT "Splitting coop's debug info into coop.dSYM"
      VERBATIM)
  else()
    find_program(LLVM_OBJCOPY NAMES llvm-objcopy objcopy REQUIRED)
    add_custom_command(TARGET coop POST_BUILD
      COMMAND "${LLVM_OBJCOPY}" --only-keep-debug "$<TARGET_FILE:coop>" "$<TARGET_FILE:coop>.debug"
      COMMAND "${LLVM_OBJCOPY}" --strip-all "--add-gnu-debuglink=$<TARGET_FILE:coop>.debug"
        "$<TARGET_FILE:coop>"
      COMMENT "Splitting coop's debug info into coop.debug"
      VERBATIM)
  endif()
endif()

install(TARGETS coop)

#=== Fuzzing =======================================================================================

# coop-fuzz runs coop's request handling in-process on libFuzzer's inputs, with ASan on top of the
# configuration's own sanitizers, and with stand-ins for LLVM's IR parsers and pass pipelines
# (src/fuzzing.h), which is why coop's sources are compiled again for it.
if(COOP_FUZZ)
  if(NOT CMAKE_CXX_COMPILER_ID MATCHES "Clang")
    message(FATAL_ERROR "COOP_FUZZ needs clang, for libFuzzer")
  endif()
  add_executable(coop-fuzz ${coop_sources} fuzz/fuzz-requests.cpp fuzz/known-fatal-errors.cpp
    fuzz/stand-ins.cpp)
  target_include_directories(coop-fuzz PRIVATE src)
  target_link_libraries(coop-fuzz PRIVATE coop_flags coop_llvm)
  target_compile_definitions(coop-fuzz PRIVATE COOP_VERSION="${PROJECT_VERSION}" COOP_FUZZING)
  target_compile_options(coop-fuzz PRIVATE -fsanitize=fuzzer-no-link,address)
  target_link_options(coop-fuzz PRIVATE -fsanitize=fuzzer,address)
endif()

#=== Tests =========================================================================================

# The end-to-end tests in tests/ need only Python's standard library.
enable_testing()
find_package(Python3 3.10 COMPONENTS Interpreter)
if(Python3_Interpreter_FOUND)
  add_test(NAME protocol
    COMMAND "${Python3_EXECUTABLE}" -m unittest discover --start-directory tests --verbose
    WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")
  set_tests_properties(protocol PROPERTIES ENVIRONMENT "COOP=$<TARGET_FILE:coop>")
else()
  message(WARNING "No Python 3 interpreter (3.10 or later), so no tests")
endif()
