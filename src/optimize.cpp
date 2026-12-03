#include "optimize.h"

#include "diagnostics.h"
#include "fuzzing.h"
#include "modules.h"

#include "llvm/ADT/StringExtras.h"
#include "llvm/ADT/StringSet.h"
#include "llvm/Analysis/CGSCCPassManager.h"
#include "llvm/Analysis/LoopAnalysisManager.h"
#include "llvm/Analysis/RuntimeLibcallInfo.h"
#include "llvm/Analysis/TargetLibraryInfo.h"
#include "llvm/IR/Module.h"
#include "llvm/IR/PassManager.h"
#include "llvm/Passes/PassBuilder.h"
#include "llvm/Passes/StandardInstrumentations.h"
#include "llvm/Support/FormatVariadic.h"
#include "llvm/Target/TargetMachine.h"
#include "llvm/Transforms/IPO/Internalize.h"

using namespace llvm;

namespace coop {

OptimizeOptions readOptimizeOptions(wire::Reader &R) {
  OptimizeOptions O;
  O.Pipeline = R.string();
  if (R.optionTag()) {
    // Each name takes at least its u32 length.
    uint32_t Count = R.listCount(4);
    O.Preserve.emplace();
    O.Preserve->reserve(Count);
    for (uint32_t I = 0; I < Count; ++I)
      O.Preserve->push_back(R.string());
  }
  O.LoopInterleaving = R.optionalBoolean();
  O.LoopUnrolling = R.optionalBoolean();
  O.MergeFunctions = R.optionalBoolean();
  if (R.optionTag()) {
    int32_t Threshold = R.i32();
    // LLVM asserts that thresholds aren't negative; -1 means the default. LLVM's inline cost
    // analysis multiplies the threshold in an int, by up to 11 (AMDGPU's and NVPTX's threshold
    // multiplier) and then 150 (the vector bonus percentage), so larger ones overflow.
    if (!R.failed() && (Threshold < -1 || Threshold > MaxInlinerThreshold))
      R.fail(formatv("invalid inliner threshold {0}", Threshold));
    O.InlinerThreshold = Threshold;
  }
  return O;
}

namespace {

void internalize(Module &M, ArrayRef<StringRef> Preserve, std::vector<Diagnostic> &Diags) {
  StringSet<> Names;
  for (StringRef Name : Preserve) {
    if (!Names.insert(Name).second)
      continue;
    const GlobalValue *GV = M.getNamedValue(Name);
    if (!GV || GV->isDeclaration())
      Diags.push_back({Severity::Warning,
                       formatv("'{0}' is to be preserved, but the module doesn't define it", Name)
                         .str()});
  }
  internalizeModule(M, [&](const GlobalValue &GV) { return Names.contains(GV.getName()); });
}

PipelineTuningOptions tuningOptions(const OptimizeOptions &O) {
  PipelineTuningOptions PTO;
  // No loop or SLP vectorization: the pass builder sets those from the optimization level of a
  // preset pipeline like default<O2>, overwriting whatever coop would set.
  PTO.LoopInterleaving = O.LoopInterleaving.value_or(PTO.LoopInterleaving);
  PTO.LoopUnrolling = O.LoopUnrolling.value_or(PTO.LoopUnrolling);
  PTO.MergeFunctions = O.MergeFunctions.value_or(PTO.MergeFunctions);
  PTO.InlinerThreshold = O.InlinerThreshold.value_or(PTO.InlinerThreshold);
  return PTO;
}

// LLVM 23 reports a fatal error, rather than a parse error, for the optimization levels Os and Oz
// as pass parameters (e.g., default<Oz> or loop-unroll<Os;...>), which no longer exist: size
// optimization comes from the optsize and minsize function attributes instead. Pass parameters
// are separated by '<', '>', and ';' (and pass names by ',', '(', and ')'), and no pass takes a
// parameter or has a name that's Os or Oz otherwise, so this finds them all.
Error checkOptimizationLevels(StringRef Pipeline) {
  SmallVector<StringRef, 16> Pieces;
  SplitString(Pipeline, Pieces, "<>;,()");
  for (StringRef Piece : Pieces)
    if (Piece == "Os" || Piece == "Oz")
      return requestError(
        ErrorCode::InvalidPipeline,
        formatv("invalid pipeline '{0}': LLVM 23 has no optimization level {1}; use O2, and give "
                "functions the {2} attribute",
                Pipeline, Piece, Piece == "Os" ? "optsize" : "minsize"));
  return Error::success();
}

} // namespace

Error optimize(Module &M, TargetMachine *TM, const OptimizeOptions &Options,
               std::vector<Diagnostic> &Diags) {
  if (Options.Preserve)
    internalize(M, *Options.Preserve, Diags);
  if (Options.Pipeline.empty())
    return Error::success();

  // Set up as opt does, in the same order (so things are destroyed in the reverse order).
  LoopAnalysisManager LAM;
  FunctionAnalysisManager FAM;
  CGSCCAnalysisManager CGAM;
  ModuleAnalysisManager MAM;
  if (TM) {
    MAM.registerPass([&] {
      const TargetOptions &TO = TM->Options;
      return RuntimeLibraryAnalysis(M.getTargetTriple(), TO.ExceptionModel, TO.FloatABIType,
                                    TO.EABIVersion, TO.MCOptions.ABIName, TO.VecLib);
    });
  }

  PassInstrumentationCallbacks PIC;
  // Honors LLVM's -print-after, -verify-each, and similar options from coop's command line.
  StandardInstrumentations SI(M.getContext(), /*DebugLogging=*/false);
  SI.registerCallbacks(PIC, &MAM);

  PassBuilder PB(TM, tuningOptions(Options), std::nullopt, &PIC);
  TargetLibraryInfoImpl TLII(M.getTargetTriple(),
                             TM ? TM->Options.VecLib : VectorLibrary::NoLibrary);
  FAM.registerPass([&] { return TargetLibraryAnalysis(TLII); });
  PB.registerModuleAnalyses(MAM);
  PB.registerCGSCCAnalyses(CGAM);
  PB.registerFunctionAnalyses(FAM);
  PB.registerLoopAnalyses(LAM);
  PB.crossRegisterProxies(LAM, FAM, CGAM, MAM);

#ifdef COOP_FUZZING
  if (!fuzzing::isAllowedPipeline(Options.Pipeline))
    return requestError(ErrorCode::InvalidPipeline,
                        formatv("invalid pipeline '{0}': not one of the fuzzer's pipelines",
                                Options.Pipeline));
#endif
  if (Error E = checkOptimizationLevels(Options.Pipeline))
    return E;
  ModulePassManager MPM;
  if (Error E = PB.parsePassPipeline(MPM, Options.Pipeline))
    return requestError(ErrorCode::InvalidPipeline,
                        formatv("invalid pipeline '{0}': {1}", Options.Pipeline,
                                toString(std::move(E))));

  size_t Before = Diags.size();
  MPM.run(M, MAM);
  if (std::optional<std::string> Message = firstError(Diags, Before))
    return requestError(ErrorCode::OptimizationFailure, "optimization failed: " + *Message);

  return verify(M, "the module after the pipeline");
}

} // namespace coop
