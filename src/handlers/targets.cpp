// The target queries: ListTargets and DescribeTarget.

#include "../protocol.h"
#include "../target.h"

#include "llvm/ADT/StringRef.h"
#include "llvm/IR/DataLayout.h"
#include "llvm/MC/MCSubtargetInfo.h"
#include "llvm/MC/TargetRegistry.h"
#include "llvm/Target/TargetMachine.h"
#include "llvm/Target/TargetOptions.h"
#include "llvm/TargetParser/Host.h"

#include <algorithm>
#include <vector>

using namespace llvm;

namespace coop {

Error handleListTargets(RequestContext &Ctx) {
  if (Error E = finishDecoding(Ctx.Request))
    return E;

  std::vector<const Target *> Targets;
  for (const Target &T : TargetRegistry::targets())
    Targets.push_back(&T);
  std::sort(Targets.begin(), Targets.end(), [](const Target *A, const Target *B) {
    return StringRef(A->getName()) < StringRef(B->getName());
  });

  wire::Writer &W = Ctx.Result;
  W.listCount(Targets.size());
  for (const Target *T : Targets) {
    W.string(T->getName());
    W.string(T->getShortDescription());
    W.boolean(T->hasTargetMachine());
  }
  return Error::success();
}

namespace {

ObjectFormat objectFormat(Triple::ObjectFormatType Format) {
  switch (Format) {
  case Triple::UnknownObjectFormat:
    return ObjectFormat::Unknown;
  case Triple::COFF:
    return ObjectFormat::COFF;
  case Triple::DXContainer:
    return ObjectFormat::DXContainer;
  case Triple::ELF:
    return ObjectFormat::ELF;
  case Triple::GOFF:
    return ObjectFormat::GOFF;
  case Triple::MachO:
    return ObjectFormat::MachO;
  case Triple::SPIRV:
    return ObjectFormat::SPIRV;
  case Triple::Wasm:
    return ObjectFormat::Wasm;
  case Triple::XCOFF:
    return ObjectFormat::XCOFF;
  }
  return ObjectFormat::Unknown;
}

} // namespace

Error handleDescribeTarget(RequestContext &Ctx) {
  TargetSpec Spec = readTargetSpec(Ctx.Request);
  if (Error E = finishDecoding(Ctx.Request))
    return E;

  Expected<ResolvedTarget> RT = resolveTarget(Spec, sys::getDefaultTargetTriple());
  if (!RT)
    return RT.takeError();
  Expected<std::unique_ptr<TargetMachine>> TM =
    createTargetMachine(*RT, TargetOptions(), std::nullopt, std::nullopt, CodeGenOptLevel::Default);
  if (!TM)
    return TM.takeError();
  const TargetMachine &M = **TM;
  const MCSubtargetInfo &STI = M.getMCSubtargetInfo();
  DataLayout DL = M.createDataLayout();

  wire::Writer &W = Ctx.Result;
  W.string(RT->TheTriple.str());
  W.string(RT->TheTarget->getName());
  W.u8(static_cast<uint8_t>(objectFormat(RT->TheTriple.getObjectFormat())));
  W.string(DL.getStringRepresentation());
  W.u32(DL.getPointerSizeInBits(0));
  W.boolean(DL.isLittleEndian());
  W.string(STI.getCPU());

  // LLVM keeps both tables sorted by name.
  ArrayRef<SubtargetFeatureKV> Features = STI.getAllProcessorFeatures();
  const FeatureBitset &Enabled = STI.getFeatureBits();
  std::vector<StringRef> EnabledNames;
  for (const SubtargetFeatureKV &F : Features)
    if (Enabled.test(F.Value))
      EnabledNames.push_back(F.key());
  W.listCount(EnabledNames.size());
  for (StringRef Name : EnabledNames)
    W.string(Name);

  ArrayRef<SubtargetSubTypeKV> CPUs = STI.getAllProcessorDescriptions();
  W.listCount(CPUs.size());
  for (const SubtargetSubTypeKV &CPU : CPUs)
    W.string(CPU.key());

  W.listCount(Features.size());
  for (const SubtargetFeatureKV &F : Features) {
    W.string(F.key());
    W.string(F.desc());
  }
  return Error::success();
}

} // namespace coop
