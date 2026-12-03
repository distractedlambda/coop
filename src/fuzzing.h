// What a fuzzer build (COOP_FUZZING, defined only for the coop-fuzz target; see fuzz/README.md)
// substitutes for LLVM's parsers, so that fuzzing exercises coop's own code rather than LLVM's
// bitcode reader and IR parser (which aren't robust against arbitrary input) or arbitrary pass
// pipelines. Implemented in fuzz/stand-ins.cpp.

#ifndef COOP_FUZZING_H
#define COOP_FUZZING_H

#ifdef COOP_FUZZING

#include "llvm/ADT/StringRef.h"

#include <optional>

namespace coop::fuzzing {

/// Returns the textual IR that a module's bytes stand for (a single byte selects one of a fixed
/// set of modules), or nothing if they stand for none.
std::optional<llvm::StringRef> standInModule(llvm::StringRef Data);

/// Whether a pipeline is one of a fixed set that a fuzzer build runs.
bool isAllowedPipeline(llvm::StringRef Pipeline);

} // namespace coop::fuzzing

#endif // COOP_FUZZING

#endif // COOP_FUZZING_H
