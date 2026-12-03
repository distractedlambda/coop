// Optimization options (docs/protocol.md, "Optimize") and running them over a module; shared by
// the Optimize request and Compile's optional optimization step.

#ifndef COOP_OPTIMIZE_H
#define COOP_OPTIMIZE_H

#include "protocol.h"
#include "wire.h"

#include "llvm/ADT/StringRef.h"
#include "llvm/Support/Error.h"

#include <cstdint>
#include <optional>
#include <vector>

namespace llvm {
class Module;
class TargetMachine;
} // namespace llvm

namespace coop {

/// The largest inliner_threshold a request may have.
constexpr int32_t MaxInlinerThreshold = 1000000;

/// An optimize_options structure, as views into the request's data.
struct OptimizeOptions {
  llvm::StringRef Pipeline;
  std::optional<std::vector<llvm::StringRef>> Preserve;
  std::optional<bool> LoopInterleaving;
  std::optional<bool> LoopUnrolling;
  std::optional<bool> MergeFunctions;
  std::optional<int32_t> InlinerThreshold;
};

OptimizeOptions readOptimizeOptions(wire::Reader &R);

/// Internalizes \p M as the options say, then runs their pipeline over it with \p TM (which may be
/// null), and verifies the result. The module's context must collect its diagnostics into
/// \p Diags (see collectDiagnostics); warnings about the options are added to it as well.
llvm::Error optimize(llvm::Module &M, llvm::TargetMachine *TM, const OptimizeOptions &Options,
                     std::vector<Diagnostic> &Diags);

} // namespace coop

#endif // COOP_OPTIMIZE_H
