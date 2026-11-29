// Collecting the diagnostics LLVM reports while carrying out a request, so they can go into the
// response (docs/protocol.md) instead of to stderr, and so error diagnostics don't make LLVM exit.

#ifndef COOP_DIAGNOSTICS_H
#define COOP_DIAGNOSTICS_H

#include "protocol.h"

#include "llvm/ADT/ArrayRef.h"

#include <optional>
#include <string>
#include <vector>

namespace llvm {
class LLVMContext;
} // namespace llvm

namespace coop {

/// Makes \p Ctx append every diagnostic it reports to \p Diags. Diagnostics that LLVM's filters
/// disable (e.g., optimization remarks that coop's command line doesn't enable) are dropped, as
/// LLVM itself would drop them. \p Diags must outlive \p Ctx's use of it.
void collectDiagnostics(llvm::LLVMContext &Ctx, std::vector<Diagnostic> &Diags);

/// Returns the message of the first error diagnostic in \p Diags at or after index \p Since.
std::optional<std::string> firstError(llvm::ArrayRef<Diagnostic> Diags, size_t Since);

} // namespace coop

#endif // COOP_DIAGNOSTICS_H
