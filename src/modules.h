// The modules of a request (docs/protocol.md, "Modules"): decoding them, loading (parsing and
// verifying) them, linking them into one, and reconciling the result with a target.

#ifndef COOP_MODULES_H
#define COOP_MODULES_H

#include "protocol.h"
#include "target.h"
#include "wire.h"

#include "llvm/ADT/StringRef.h"
#include "llvm/Support/Error.h"

#include <cstdint>
#include <memory>
#include <vector>

namespace llvm {
class LLVMContext;
class Module;
class TargetMachine;
class Twine;
class raw_ostream;
} // namespace llvm

namespace coop {

/// A request's modules, as views into the request's data.
struct ModuleInputs {
  std::vector<llvm::StringRef> Modules;
  bool LinkOnlyNeeded = false;
};

/// The format of a module in a response (Optimize's output_format, Compile's final_module).
enum class ModuleFormat : uint8_t {
  Bitcode = 0,
  Text = 1,
};

/// Decodes a module format; \p What names it in the reader's failure message.
ModuleFormat readModuleFormat(wire::Reader &R, llvm::StringRef What);

/// Writes \p M to \p OS in \p Format.
void writeModule(const llvm::Module &M, ModuleFormat Format, llvm::raw_ostream &OS);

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
