# CMake toolchain of the `release` preset: on Linux, release builds are fully static executables
# against musl (see musl-toolchain.cmake); elsewhere, the host's toolchain is used as is.

if(CMAKE_HOST_SYSTEM_NAME STREQUAL "Linux")
  include("${CMAKE_CURRENT_LIST_DIR}/musl-toolchain.cmake")
endif()
