// The Info request: describes this process and its host.

#include "../protocol.h"

#include "llvm/ADT/StringMap.h"
#include "llvm/ADT/StringRef.h"
#include "llvm/Config/llvm-config.h"
#include "llvm/TargetParser/Host.h"

#include <algorithm>
#include <string>
#include <vector>

using namespace llvm;

namespace coop {

Error handleInfo(RequestContext &Ctx) {
  if (Error E = finishDecoding(Ctx.Request))
    return E;

  wire::Writer &W = Ctx.Result;
  W.u32(ProtocolVersion);
  W.string(COOP_VERSION);
  W.string(LLVM_VERSION_STRING);
  W.string(sys::getProcessTriple());
  W.string(sys::getDefaultTargetTriple());
  W.string(sys::getHostCPUName());

  StringMap<bool> Features = sys::getHostCPUFeatures();
  std::vector<std::string> Flags;
  Flags.reserve(Features.size());
  for (const auto &Feature : Features)
    Flags.push_back((Feature.getValue() ? "+" : "-") + Feature.getKey().str());
  // Sort by name, ignoring the sign.
  std::sort(Flags.begin(), Flags.end(), [](const std::string &A, const std::string &B) {
    return StringRef(A).drop_front() < StringRef(B).drop_front();
  });
  W.listCount(Flags.size());
  for (const std::string &Flag : Flags)
    W.string(Flag);

  return Error::success();
}

} // namespace coop
