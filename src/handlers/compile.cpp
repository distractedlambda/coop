// The Compile request.

#include "../diagnostics.h"
#include "../modules.h"
#include "../optimize.h"
#include "../protocol.h"
#include "../target.h"

#include "llvm/ADT/SmallVector.h"
#include "llvm/CodeGen/MachineModuleInfo.h"
#include "llvm/IR/LLVMContext.h"
#include "llvm/IR/LegacyPassManager.h"
#include "llvm/IR/Module.h"
#include "llvm/Support/CodeGen.h"
#include "llvm/MC/MCContext.h"
#include "llvm/Support/FormatVariadic.h"
#include "llvm/Support/SourceMgr.h"
#include "llvm/Support/raw_ostream.h"
#include "llvm/Target/TargetMachine.h"

#include <memory>
#include <optional>

using namespace llvm;

namespace coop {

namespace {

enum class OutputKind : uint8_t {
  Object = 0,
  Assembly = 1,
};

struct CodegenOptions {
  OutputKind Kind = OutputKind::Object;
  MachineOptions Machine;
};

// The wire's enums, in order; 0 means the default for the models.
constexpr CodeGenOptLevel OptLevels[] = {CodeGenOptLevel::None, CodeGenOptLevel::Less,
                                         CodeGenOptLevel::Default, CodeGenOptLevel::Aggressive};
constexpr Reloc::Model RelocModels[] = {Reloc::Static, Reloc::PIC_, Reloc::DynamicNoPIC,
                                        Reloc::ROPI,   Reloc::RWPI, Reloc::ROPI_RWPI};
constexpr CodeModel::Model CodeModels[] = {CodeModel::Tiny, CodeModel::Small, CodeModel::Kernel,
                                           CodeModel::Medium, CodeModel::Large};

CodegenOptions readCodegenOptions(wire::Reader &R) {
  CodegenOptions O;
  O.Kind = static_cast<OutputKind>(R.enumValue(1, /*ZeroIsValid=*/true, "output kind"));
  O.Machine.OptLevel = OptLevels[R.enumValue(3, /*ZeroIsValid=*/true, "optimization level")];
  if (uint8_t RM = R.enumValue(6, /*ZeroIsValid=*/true, "relocation model"))
    O.Machine.RelocModel = RelocModels[RM - 1];
  if (uint8_t CM = R.enumValue(5, /*ZeroIsValid=*/true, "code model"))
    O.Machine.CodeModel = CodeModels[CM - 1];
  O.Machine.FunctionSections = R.optionalBoolean();
  O.Machine.DataSections = R.optionalBoolean();
  return O;
}

} // namespace

Error handleCompile(RequestContext &Ctx) {
  wire::Reader &R = Ctx.Request;
  ModuleInputs Inputs = readModules(R);
  TargetSpec Spec = readTargetSpec(R);
  std::optional<OptimizeOptions> Optimize;
  if (R.optionTag())
    Optimize = readOptimizeOptions(R);
  CodegenOptions Options = readCodegenOptions(R);
  std::optional<ModuleFormat> FinalModule;
  if (R.optionTag())
    FinalModule = readModuleFormat(R, "final module format");
  if (Error E = finishDecoding(R))
    return E;

  LLVMContext Context;
  collectDiagnostics(Context, Ctx.Diagnostics);
  Expected<std::unique_ptr<Module>> M = loadModules(Inputs, Context, Ctx.Diagnostics);
  if (!M)
    return M.takeError();
  Expected<std::unique_ptr<TargetMachine>> TM = setUpTarget(**M, Spec, Options.Machine);
  if (!TM)
    return TM.takeError();
  if (Optimize)
    if (Error E = optimize(**M, TM->get(), *Optimize, Ctx.Diagnostics))
      return E;
  // After the pipeline, which may have dropped unused thread-local variables.
  if (Error E = checkThreadLocals(**M, **TM))
    return E;

  // Code generation writes into a buffer of its own, which starts empty: object writers can seek
  // within their output.
  SmallVector<char, 0> Output;
  {
    raw_svector_ostream OS(Output);
    legacy::PassManager PM;
    size_t Before = Ctx.Diagnostics.size();
    bool Object = Options.Kind == OutputKind::Object;
    // The pass manager owns the pass, even if adding the rest fails.
    auto *MMIWP = new MachineModuleInfoWrapperPass(TM->get());
    // MC reports errors to its context, which forwards them to the LLVMContext only once code
    // generation starts; before that (e.g., when a target can't make an object writer), they
    // would go to stderr.
    MMIWP->getMMI().getContext().setDiagnosticHandler(
      [&](const SMDiagnostic &D, bool, const SourceMgr &, std::vector<const MDNode *> &) {
        Severity Sev = D.getKind() == SourceMgr::DK_Error     ? Severity::Error
                       : D.getKind() == SourceMgr::DK_Warning ? Severity::Warning
                       : D.getKind() == SourceMgr::DK_Remark  ? Severity::Remark
                                                              : Severity::Note;
        Ctx.Diagnostics.push_back({Sev, D.getMessage().str()});
      });
    // The modules were verified when they were loaded, and again after a pipeline, so the
    // verifier needn't run again. This adds the analyses llc adds, too.
    if ((*TM)->addPassesToEmitFile(
          PM, OS, nullptr, Object ? CodeGenFileType::ObjectFile : CodeGenFileType::AssemblyFile,
          /*DisableVerify=*/true, MMIWP)) {
      std::string Message = formatv("'{0}' can't emit {1}", (*TM)->getTargetTriple().str(),
                                    Object ? "object files" : "assembly")
                              .str();
      if (std::optional<std::string> Reason = firstError(Ctx.Diagnostics, Before))
        Message += " (" + *Reason + ")";
      return requestError(ErrorCode::Unsupported, Message);
    }

    PM.run(**M);
    if (std::optional<std::string> Message = firstError(Ctx.Diagnostics, Before))
      return requestError(ErrorCode::CodegenFailure,
                          "code generation failed: " + StringRef(*Message).rtrim());
  }

  Ctx.Result.bytes(StringRef(Output.data(), Output.size()));
  // The module as code generation left it: its IR passes (e.g., CodeGenPrepare, atomic expansion,
  // the stack protector) change it as they go.
  Ctx.Result.optionTag(FinalModule.has_value());
  if (FinalModule)
    Ctx.Result.bytesWith([&](raw_ostream &OS) { writeModule(**M, *FinalModule, OS); });
  return Error::success();
}

} // namespace coop
