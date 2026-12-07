#include "modules.h"

#include "diagnostics.h"
#include "fuzzing.h"

#include "llvm/Bitcode/BitcodeReader.h"
#include "llvm/Bitcode/BitcodeWriter.h"
#include "llvm/IR/DataLayout.h"
#include "llvm/IR/LLVMContext.h"
#include "llvm/IR/Module.h"
#include "llvm/IR/Verifier.h"
#include "llvm/IRReader/IRReader.h"
#include "llvm/Linker/Linker.h"
#include "llvm/Support/FormatVariadic.h"
#include "llvm/Support/MemoryBuffer.h"
#include "llvm/Support/SourceMgr.h"
#include "llvm/Support/raw_ostream.h"
#include "llvm/Target/TargetMachine.h"

using namespace llvm;

namespace coop {

ModuleFormat readModuleFormat(wire::Reader &R, StringRef What) {
  return static_cast<ModuleFormat>(
    R.enumValue(static_cast<uint8_t>(ModuleFormat::Text), /*ZeroIsValid=*/true, What));
}

void writeModule(const Module &M, ModuleFormat Format, raw_ostream &OS) {
  if (Format == ModuleFormat::Text) {
    M.print(OS, nullptr);
    return;
  }
  // The bitcode writer appends straight to the vector of a raw_svector_ostream (as the response
  // writer's are), and backpatches block lengths by their word offsets from the vector's start,
  // so bitcode that starts at an offset that isn't a multiple of 4 comes out corrupt (or fails an
  // assertion). Its own buffer starts at 0.
  SmallVector<char, 0> Buffer;
  raw_svector_ostream BufferOS(Buffer);
  WriteBitcodeToFile(M, BufferOS);
  OS << StringRef(Buffer.data(), Buffer.size());
}

ModuleInputs readModules(wire::Reader &R) {
  ModuleInputs Inputs;
  // Each module takes at least its u32 length.
  uint32_t Count = R.listCount(4);
  if (!R.failed() && Count == 0)
    R.fail("a request needs at least one module");
  Inputs.Modules.reserve(Count);
  for (uint32_t I = 0; I < Count; ++I)
    Inputs.Modules.push_back(R.bytes());
  Inputs.LinkOnlyNeeded = R.boolean();
  return Inputs;
}

namespace {

Expected<std::unique_ptr<Module>> parseModule(StringRef Data, unsigned Number,
                                              LLVMContext &Ctx) {
#ifdef COOP_FUZZING
  std::optional<StringRef> StandIn = fuzzing::standInModule(Data);
  if (!StandIn)
    return requestError(ErrorCode::InvalidModule,
                        formatv("module {0}: not one of the fuzzer's modules", Number));
  Data = *StandIn;
#endif
  // The textual IR parser needs a null-terminated buffer, which a view into a request isn't; the
  // bitcode reader doesn't, and copying a large module would be a waste. The buffer gets no name,
  // so that no made-up name ends up as the module's source file name.
  std::unique_ptr<MemoryBuffer> Copy;
  MemoryBufferRef Buffer(Data, "");
  if (!isBitcode(reinterpret_cast<const unsigned char *>(Data.begin()),
                 reinterpret_cast<const unsigned char *>(Data.end()))) {
    Copy = MemoryBuffer::getMemBufferCopy(Data, "");
    Buffer = Copy->getMemBufferRef();
  }

  SMDiagnostic Err;
  std::unique_ptr<Module> M = parseIR(Buffer, Err, Ctx);
  if (!M) {
    std::string Where = formatv("module {0}", Number).str();
    if (Err.getLineNo() > 0)
      Where += formatv(":{0}:{1}", Err.getLineNo(), Err.getColumnNo() + 1).str();
    return requestError(ErrorCode::InvalidModule, Where + ": " + Err.getMessage());
  }
  M->setModuleIdentifier(formatv("module {0}", Number).str());
  return std::move(M);
}

} // namespace

Error verify(const Module &M, const Twine &What) {
  std::string Message;
  raw_string_ostream OS(Message);
  if (!verifyModule(M, &OS))
    return Error::success();
  StringRef Trimmed = StringRef(Message).rtrim();
  return requestError(ErrorCode::VerificationFailure,
                      What + " doesn't pass the verifier: " + Trimmed);
}

Expected<std::unique_ptr<Module>> loadModules(const ModuleInputs &Inputs, LLVMContext &Ctx,
                                              const std::vector<Diagnostic> &Diags) {
  std::vector<std::unique_ptr<Module>> Modules;
  Modules.reserve(Inputs.Modules.size());
  for (size_t I = 0; I < Inputs.Modules.size(); ++I) {
    unsigned Number = static_cast<unsigned>(I + 1);
    Expected<std::unique_ptr<Module>> M = parseModule(Inputs.Modules[I], Number, Ctx);
    if (!M)
      return M.takeError();
    if (Error E = verify(**M, formatv("module {0}", Number)))
      return std::move(E);
    Modules.push_back(std::move(*M));
  }

  std::unique_ptr<Module> Primary = std::move(Modules.front());
  unsigned Flags = Inputs.LinkOnlyNeeded ? Linker::Flags::LinkOnlyNeeded : Linker::Flags::None;
  for (size_t I = 1; I < Modules.size(); ++I) {
    size_t Before = Diags.size();
    // The linker reports what went wrong as error diagnostics.
    if (Linker::linkModules(*Primary, std::move(Modules[I]), Flags)) {
      std::string Message = formatv("module {0} can't be linked: ", I + 1).str();
      Message += firstError(Diags, Before).value_or("the IR linker failed");
      return requestError(ErrorCode::LinkFailure, Message);
    }
  }
  return std::move(Primary);
}

namespace {

// Fails with target_mismatch if M has a triple that isn't TargetTriple.
Error checkTriple(const Module &M, const Triple &TargetTriple) {
  if (M.getTargetTriple().empty())
    return Error::success();
  std::string Normalized = Triple::normalize(M.getTargetTriple().str());
  if (Normalized != Triple::normalize(TargetTriple.str()))
    return requestError(ErrorCode::TargetMismatch,
                        formatv("the module's triple, '{0}', isn't the target's, '{1}'",
                                M.getTargetTriple().str(), TargetTriple.str()));
  return Error::success();
}

} // namespace

Error reconcileWithTarget(Module &M, const TargetMachine &TM) {
  const Triple &TargetTriple = TM.getTargetTriple();
  if (Error E = checkTriple(M, TargetTriple))
    return E;
  if (M.getTargetTriple().empty())
    M.setTargetTriple(TargetTriple);

  DataLayout TargetLayout = TM.createDataLayout();
  if (M.getDataLayoutStr().empty()) {
    M.setDataLayout(TargetLayout);
  } else if (M.getDataLayout() != TargetLayout) {
    return requestError(ErrorCode::TargetMismatch,
                        formatv("the module's data layout, '{0}', isn't the target's, '{1}'",
                                M.getDataLayoutStr(), TargetLayout.getStringRepresentation()));
  }
  return Error::success();
}

Expected<std::unique_ptr<TargetMachine>> setUpTarget(Module &M, const TargetSpec &Spec,
                                                     const MachineOptions &Options) {
  if (!Spec.Triple && M.getTargetTriple().empty())
    return requestError(ErrorCode::InvalidTargetSpec,
                        "the target spec has no triple, and neither does the module");
  Expected<ResolvedTarget> RT = resolveTarget(Spec, M.getTargetTriple().str());
  if (!RT)
    return RT.takeError();
  // Before the TargetMachine is made from the module's flags, which may be for another target.
  if (Error E = checkTriple(M, RT->TheTriple))
    return std::move(E);
  Expected<std::unique_ptr<TargetMachine>> TM = createTargetMachineForModule(*RT, M, Options);
  if (!TM)
    return TM.takeError();
  if (Error E = reconcileWithTarget(M, **TM))
    return std::move(E);
  return TM;
}

} // namespace coop
