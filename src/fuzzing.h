// What a fuzzer build (COOP_FUZZING, defined only for the coop-fuzz target; see fuzz/README.md)
// substitutes for LLVM's parsers, so that fuzzing exercises coop's own code rather than LLVM's
// bitcode reader and IR parser (which aren't robust against arbitrary input) or arbitrary pass
// pipelines (implemented in fuzz/stand-ins.cpp); and the requests it keeps from LLVM because
// LLVM is known to report fatal errors for them (fuzz/known-fatal-errors.cpp).

#ifndef COOP_FUZZING_H
#define COOP_FUZZING_H

#ifdef COOP_FUZZING

#include "target.h"

#include "llvm/ADT/StringRef.h"
#include "llvm/Support/Error.h"

#include <optional>

namespace coop::fuzzing {

/// Returns the textual IR that a module's bytes stand for (a single byte selects one of a fixed
/// set of modules), or nothing if they stand for none.
std::optional<llvm::StringRef> standInModule(llvm::StringRef Data);

/// Whether a pipeline is one of a fixed set that a fuzzer build runs.
bool isAllowedPipeline(llvm::StringRef Pipeline);

/// Fails with unsupported for a resolved target spec that LLVM is known to report a fatal error
/// for (once it makes a TargetMachine or a subtarget), which coop itself leaves to LLVM.
llvm::Error avoidFatalTargetSpec(const ResolvedTarget &RT);

/// Fails with unsupported for an ABI name (from a module's "target-abi" flag) that LLVM is known
/// to report a fatal error for with \p RT, which coop itself leaves to LLVM.
llvm::Error avoidFatalABI(const ResolvedTarget &RT, llvm::StringRef ABIName);

/// Fails with unsupported for a relocation or code model that LLVM is known to report a fatal
/// error for with \p RT, which coop itself leaves to LLVM.
llvm::Error avoidFatalModels(const ResolvedTarget &RT, std::optional<llvm::Reloc::Model> RM,
                             std::optional<llvm::CodeModel::Model> CM);

} // namespace coop::fuzzing

#endif // COOP_FUZZING

#endif // COOP_FUZZING_H
