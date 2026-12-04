// Target specs (docs/protocol.md): decoding them, and resolving them to an LLVM target, a CPU, and
// a feature string, and from there to a TargetMachine. Shared by every request kind that takes a
// target spec.

#ifndef COOP_TARGET_H
#define COOP_TARGET_H

#include "wire.h"

#include "llvm/ADT/StringRef.h"
#include "llvm/Support/CodeGen.h"
#include "llvm/Support/Error.h"
#include "llvm/TargetParser/Triple.h"

#include <memory>
#include <optional>
#include <string>

namespace llvm {
class Module;
class Target;
class TargetMachine;
class TargetOptions;
} // namespace llvm

namespace coop {

/// A target spec as a request carries it.
struct TargetSpec {
  /// Absent means the request kind's default (e.g., the primary module's triple).
  std::optional<llvm::StringRef> Triple;
  /// Empty means the target's default; "native" means the host's CPU and features.
  llvm::StringRef CPU;
  /// Comma-separated "+name"/"-name" items.
  llvm::StringRef Features;
};

/// Decodes a target_spec. The spec's strings are views into the reader's data.
TargetSpec readTargetSpec(wire::Reader &R);

/// A target spec that has been checked against its target.
struct ResolvedTarget {
  /// The normalized triple.
  llvm::Triple TheTriple;
  const llvm::Target *TheTarget = nullptr;
  /// A CPU name that's valid for the target, or empty for the target's default.
  std::string CPU;
  /// A feature string whose every item is "+name" or "-name" for a feature the target has. For
  /// "native", the host's features come first, followed by the spec's.
  std::string Features;
};

/// Resolves \p Spec, using \p DefaultTriple if it has no triple. Fails with unknown_target if no
/// registered target matches the triple, and with invalid_target_spec for a CPU or feature that
/// the target doesn't have (so that LLVM never sees one: it would only print a warning).
llvm::Expected<ResolvedTarget> resolveTarget(const TargetSpec &Spec,
                                             llvm::StringRef DefaultTriple);

/// Creates a TargetMachine for a resolved target. Fails with unsupported if the target has none,
/// or if it doesn't support \p RM or \p CM (which LLVM would report as a fatal error).
llvm::Expected<std::unique_ptr<llvm::TargetMachine>>
createTargetMachine(const ResolvedTarget &RT, const llvm::TargetOptions &Options,
                    std::optional<llvm::Reloc::Model> RM, std::optional<llvm::CodeModel::Model> CM,
                    llvm::CodeGenOptLevel OL);

/// The choices about a TargetMachine that a request makes (docs/protocol.md, "Target
/// machines"). An absent model or section option leaves the choice to the module or the target.
struct MachineOptions {
  std::optional<llvm::Reloc::Model> RelocModel;
  std::optional<llvm::CodeModel::Model> CodeModel;
  llvm::CodeGenOptLevel OptLevel = llvm::CodeGenOptLevel::Default;
  std::optional<bool> FunctionSections;
  std::optional<bool> DataSections;
};

/// Creates the TargetMachine that optimizes and compiles \p M for \p RT. As LLVM's LTO does, the
/// relocation and code models that \p Options leave open come from \p M's module flags if it has
/// them, and so do the ABI name and the large-data threshold; LLVM's other TargetOptions are as
/// llc and clang have them by default.
llvm::Expected<std::unique_ptr<llvm::TargetMachine>>
createTargetMachineForModule(const ResolvedTarget &RT, llvm::Module &M,
                             const MachineOptions &Options);

/// Fails with unsupported if \p M has thread-local variables and \p TM's target can't compile
/// them (where LLVM would fail an assertion, crash, or quietly compile them as for another
/// object format or operating system).
llvm::Error checkThreadLocals(const llvm::Module &M, const llvm::TargetMachine &TM);

} // namespace coop

#endif // COOP_TARGET_H
