#include "target.h"

#include "protocol.h"

#include "llvm/ADT/StringMap.h"
#include "llvm/ADT/SmallVector.h"
#include "llvm/MC/MCSubtargetInfo.h"
#include "llvm/MC/TargetRegistry.h"
#include "llvm/Support/FormatVariadic.h"
#include "llvm/Target/TargetMachine.h"
#include "llvm/Target/TargetOptions.h"
#include "llvm/TargetParser/Host.h"

#include <algorithm>
#include <vector>

using namespace llvm;

namespace coop {

TargetSpec readTargetSpec(wire::Reader &R) {
  TargetSpec Spec;
  if (R.optionTag())
    Spec.Triple = R.string();
  Spec.CPU = R.string();
  Spec.Features = R.string();
  return Spec;
}

namespace {

bool hasFeature(const MCSubtargetInfo &STI, StringRef Name) {
  ArrayRef<SubtargetFeatureKV> Table = STI.getAllProcessorFeatures();
  const SubtargetFeatureKV *Found = lower_bound(Table, Name);
  return Found != Table.end() && StringRef(Found->key()) == Name;
}

// Checks the spec's feature string item by item and appends its items to Out.
Error appendFeatures(const MCSubtargetInfo &STI, const Target &T, StringRef Features,
                     std::vector<std::string> &Out) {
  SmallVector<StringRef, 16> Items;
  // LLVM ignores empty items too.
  Features.split(Items, ',', -1, /*KeepEmpty=*/false);
  for (StringRef Item : Items) {
    if (!Item.starts_with("+") && !Item.starts_with("-"))
      return requestError(ErrorCode::InvalidTargetSpec,
                          formatv("feature '{0}' doesn't start with '+' or '-'", Item));
    if (!hasFeature(STI, Item.drop_front()))
      return requestError(
        ErrorCode::InvalidTargetSpec,
        formatv("target {0} has no feature '{1}'", T.getName(), Item.drop_front()));
    Out.push_back(Item.str());
  }
  return Error::success();
}

} // namespace

Expected<ResolvedTarget> resolveTarget(const TargetSpec &Spec, StringRef DefaultTriple) {
  ResolvedTarget RT;
  RT.TheTriple = Triple(Triple::normalize(Spec.Triple.value_or(DefaultTriple)));

  std::string Message;
  RT.TheTarget = TargetRegistry::lookupTarget(RT.TheTriple, Message);
  if (!RT.TheTarget)
    return requestError(ErrorCode::UnknownTarget, Message);
  const Target &T = *RT.TheTarget;

  // A subtarget with the target's defaults, to check the CPU and features against.
  std::unique_ptr<MCSubtargetInfo> STI(T.createMCSubtargetInfo(RT.TheTriple, "", ""));
  if (!STI) {
    if (Spec.CPU.empty() && Spec.Features.empty())
      return RT;
    return requestError(ErrorCode::Unsupported,
                        formatv("target {0} has no subtargets, so it takes no CPU or features",
                                T.getName()));
  }

  std::vector<std::string> Features;
  if (Spec.CPU == "native") {
    // Checking the CPU's name isn't enough: a host CPU can be "generic", which most targets
    // accept, and some feature names (e.g., "aes") exist on several architectures.
    Triple Host(sys::getProcessTriple());
    if (RT.TheTriple.getArch() != Host.getArch())
      return requestError(
        ErrorCode::InvalidTargetSpec,
        formatv("'native' needs the host's architecture, {0}, but '{1}' is for {2}",
                Host.getArchName(), RT.TheTriple.str(), RT.TheTriple.getArchName()));
    RT.CPU = sys::getHostCPUName().str();
    if (!STI->isCPUStringValid(RT.CPU))
      return requestError(ErrorCode::InvalidTargetSpec,
                          formatv("the host's CPU, '{0}', isn't a CPU of target {1} (for '{2}')",
                                  RT.CPU, T.getName(), RT.TheTriple.str()));
    // The host's features come from LLVM itself, so leave out the few the target may not know
    // about rather than blaming the client.
    StringMap<bool> HostFeatures = sys::getHostCPUFeatures();
    for (const auto &F : HostFeatures)
      if (hasFeature(*STI, F.getKey()))
        Features.push_back((F.getValue() ? "+" : "-") + F.getKey().str());
    std::sort(Features.begin(), Features.end(), [](const std::string &A, const std::string &B) {
      return StringRef(A).drop_front() < StringRef(B).drop_front();
    });
  } else if (!Spec.CPU.empty()) {
    if (!STI->isCPUStringValid(Spec.CPU))
      return requestError(ErrorCode::InvalidTargetSpec,
                          formatv("'{0}' isn't a CPU of target {1} (for '{2}')", Spec.CPU,
                                  T.getName(), RT.TheTriple.str()));
    RT.CPU = Spec.CPU.str();
  }

  if (Error E = appendFeatures(*STI, T, Spec.Features, Features))
    return std::move(E);
  RT.Features = join(Features, ",");
  return RT;
}

Expected<std::unique_ptr<TargetMachine>>
createTargetMachine(const ResolvedTarget &RT, const TargetOptions &Options,
                    std::optional<Reloc::Model> RM, std::optional<CodeModel::Model> CM,
                    CodeGenOptLevel OL) {
  const Target &T = *RT.TheTarget;
  if (!T.hasTargetMachine())
    return requestError(ErrorCode::Unsupported,
                        formatv("target {0} has no code generator", T.getName()));
  std::unique_ptr<TargetMachine> TM(
    T.createTargetMachine(RT.TheTriple, RT.CPU, RT.Features, Options, RM, CM, OL));
  if (!TM)
    return requestError(ErrorCode::Unsupported,
                        formatv("target {0} can't make a target machine for '{1}'", T.getName(),
                                RT.TheTriple.str()));
  return std::move(TM);
}

} // namespace coop
