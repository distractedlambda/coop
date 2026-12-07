// The Optimize request.

#include "../diagnostics.h"
#include "../modules.h"
#include "../optimize.h"
#include "../protocol.h"
#include "../target.h"

#include "llvm/IR/LLVMContext.h"
#include "llvm/IR/Module.h"
#include "llvm/Support/raw_ostream.h"
#include "llvm/Target/TargetMachine.h"

#include <memory>
#include <optional>

using namespace llvm;

namespace coop {

Error handleOptimize(RequestContext &Ctx) {
  wire::Reader &R = Ctx.Request;
  ModuleInputs Inputs = readModules(R);
  std::optional<TargetSpec> Spec;
  if (R.optionTag())
    Spec = readTargetSpec(R);
  OptimizeOptions Options = readOptimizeOptions(R);
  ModuleFormat Format = readModuleFormat(R, "output format");
  if (Error E = finishDecoding(R))
    return E;

  LLVMContext Context;
  collectDiagnostics(Context, Ctx.Diagnostics);
  Expected<std::unique_ptr<Module>> M = loadModules(Inputs, Context, Ctx.Diagnostics);
  if (!M)
    return M.takeError();

  // Without a spec, the module's triple (if any) picks the target, as a spec without a triple
  // would.
  std::unique_ptr<TargetMachine> TM;
  if (Spec || !(*M)->getTargetTriple().empty()) {
    Expected<std::unique_ptr<TargetMachine>> Made =
      setUpTarget(**M, Spec.value_or(TargetSpec()), MachineOptions());
    if (!Made)
      return Made.takeError();
    TM = std::move(*Made);
  }

  if (Error E = optimize(**M, TM.get(), Options, Ctx.Diagnostics))
    return E;

  Ctx.Result.bytesWith([&](raw_ostream &OS) { writeModule(**M, Format, OS); });
  return Error::success();
}

} // namespace coop
