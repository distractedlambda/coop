# Third-party licenses

`coop -licenses` prints coop's own `LICENSE` and the files here, which CMakeLists.txt embeds in
the executable. Several of these licenses require copies in binary form to carry their notices;
embedding them means the executable alone does, without a separate file next to it.

| file | what | where it comes from | in which builds |
|---|---|---|---|
| `LLVM.txt` | LLVM: Apache-2.0 WITH LLVM-exception, plus the legacy UIUC license of older code | `llvm/LICENSE.TXT` | all |
| `LLVM-regex.txt` | LLVM's regular-expression library (Henry Spencer's, and BSD-licensed code from the University of California) | `llvm/lib/Support/COPYRIGHT.regex` | all |
| `xxHash.txt` | xxHash (BSD-2-Clause) | the header comment of `llvm/lib/Support/xxhash.cpp` | all |
| `Unicode.txt` | Unicode, Inc.'s license, for ConvertUTF and LLVM's generated Unicode name tables | the header comments of `llvm/lib/Support/ConvertUTF.cpp` and `UnicodeNameToCodepointGenerated.cpp` | all |
| `musl.txt` | musl (MIT, with notes on parts under other permissive terms) | `COPYRIGHT` of the musl release in the Alpine sysroot (1.2.6 in Alpine 3.24) | musl builds |
| `mimalloc.txt` | mimalloc (MIT) | `LICENSE` of the pinned mimalloc release | builds with `COOP_MIMALLOC` (musl builds) |
| `libcxx.txt` | libc++ and libc++abi: Apache-2.0 WITH LLVM-exception, plus the legacy UIUC and MIT licenses of older code | `libcxx/LICENSE.TXT` (libc++abi's `LICENSE.TXT` is the same but for the library's name) | cross builds for macOS (`*-macos` presets), which link them statically |

Not listed, because their licenses ask nothing of binaries: LLVM's BLAKE3 (CC0 or Apache-2.0,
taken as CC0), MD5, SHA-1, and SHA-256 (public domain); and, in musl builds, libstdc++ and libgcc,
whose GCC Runtime Library Exception lets programs compiled with clang (an "eligible compilation
process") carry them under any terms. macOS builds link Apple's C library (libSystem) dynamically,
from the system, and so do native builds on macOS with Apple's C++ library. The cross builds'
SDK has Apple's headers by way of Zig (`scripts/make-macos-sdk.sh`), as Xcode's SDK would.

The texts come from LLVM 23.1.6, musl 1.2.6, and mimalloc 3.7.1. When `scripts/versions.sh`
moves to new releases (or a new Alpine release changes musl), compare the files here with the new
sources, and look for new third-party code in LLVM (e.g., `grep -rlI 'Copyright (c)' llvm/lib`).
