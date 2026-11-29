// The modules of a request (docs/protocol.md, "Modules"): decoding them, loading (parsing and
// verifying) them, linking them into one, and reconciling the result with a target.

#ifndef COOP_MODULES_H
#define COOP_MODULES_H

#include "protocol.h"
#include "target.h"
#include "wire.h"

#include "llvm/ADT/StringRef.h"
#include "llvm/Support/Error.h"

#include <memory>
#include <vector>

namespace llvm {
class LLVMContext;
class Module;
class TargetMachine;
class Twine;
} // namespace llvm

namespace coop {

/// A request's modules, as views into the request's data.
struct ModuleInputs {
  std::vector<llvm::StringRef> Modules;
  bool LinkOnlyNeeded = false;
};

/// Decodes a modules structure. An empty list makes the reader fail.
ModuleInputs readModules(wire::Reader &R);

/// Parses, verifies, and links a request's modules in \p Ctx, whose diagnostics must already be
/// collected into \p Diags (see collectDiagnostics). Returns the linked module.
llvm::Expected<std::unique_ptr<llvm::Module>>
loadModules(const ModuleInputs &Inputs, llvm::LLVMContext &Ctx,
            const std::vector<Diagnostic> &Diags);

/// Runs the verifier over \p M, failing with verification_failure; \p What names the module in
/// the message.
llvm::Error verify(const llvm::Module &M, const llvm::Twine &What);

/// Gives \p M the triple and data layout of \p TM if it has none, and fails with target_mismatch
/// if it has different ones.
llvm::Error reconcileWithTarget(llvm::Module &M, const llvm::TargetMachine &TM);

/// Sets up the target of a request that takes modules and a target spec: resolves \p Spec with
/// \p M's triple as its default (failing with invalid_target_spec if neither has a triple),
/// creates the TargetMachine for \p M (see createTargetMachineForModule), and reconciles \p M
/// with it.
llvm::Expected<std::unique_ptr<llvm::TargetMachine>>
setUpTarget(llvm::Module &M, const TargetSpec &Spec, const MachineOptions &Options);

} // namespace coop

#endif // COOP_MODULES_H
