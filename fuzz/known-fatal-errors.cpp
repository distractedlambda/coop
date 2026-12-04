// The requests that a fuzzer build of coop keeps from LLVM (see src/fuzzing.h) because LLVM 23 is
// known to report a fatal error for them, in a release build as in the others. coop itself
// leaves these to LLVM: it checks requests only for what a release build of LLVM would get
// wrong quietly, or with undefined behavior (docs/protocol.md lists the known fatal errors). But
// a fuzzer stops at every crash, so without these it would find them again and again rather
// than anything new. Each was a finding of coop-fuzz or of a sweep, and each comment quotes
// LLVM's message.

#include "fuzzing.h"
#include "protocol.h"

#include "llvm/ADT/STLExtras.h"
#include "llvm/MC/MCSubtargetInfo.h"
#include "llvm/MC/TargetRegistry.h"
#include "llvm/Support/FormatVariadic.h"
#include "llvm/TargetParser/AMDGPUTargetParser.h"
#include "llvm/TargetParser/RISCVISAInfo.h"

#include <memory>
#include <string>
#include <vector>

using namespace llvm;

namespace coop::fuzzing {

namespace {

Error knownFatalError(const Twine &What) {
  return requestError(ErrorCode::Unsupported,
                      "LLVM reports a fatal error for " + What + " (which a fuzzer build avoids)");
}

std::unique_ptr<MCSubtargetInfo> subtarget(const ResolvedTarget &RT) {
  return std::unique_ptr<MCSubtargetInfo>(
    RT.TheTarget->createMCSubtargetInfo(RT.TheTriple, RT.CPU, RT.Features));
}

// LLVM matches AMDGPU's architecture by its prefix (e.g., "amdgpu12.7"), and AMDGPU's
// TargetMachine reports a fatal error for a subarchitecture it doesn't know ("unknown subarch
// amdgpu12.7"), or for a CPU of another one than the triple's ("invalid cpu 'gfx1100' for
// subarch amdgpu9"). These are its own checks (AMDGPUTargetMachine.cpp).
Error checkAMDGPU(const ResolvedTarget &RT) {
  const Triple &TT = RT.TheTriple;
  if (!TT.isAMDGCN())
    return Error::success();
  if (TT.getSubArch() == Triple::NoSubArch) {
    if (TT.getArchName().size() != 6)
      return knownFatalError(formatv("the AMDGPU subarchitecture '{0}'", TT.getArchName()));
    return Error::success();
  }
  AMDGPU::GPUKind Kind = AMDGPU::parseArchAMDGCN(RT.CPU);
  Triple::SubArchType CPUSubArch = AMDGPU::getSubArch(Kind);
  if (Kind != AMDGPU::GK_NONE && CPUSubArch != TT.getSubArch() &&
      TT.getSubArch() != AMDGPU::getMajorSubArch(CPUSubArch))
    return knownFatalError(
      formatv("CPU '{0}' with subarchitecture '{1}'", RT.CPU, TT.getArchName()));
  return Error::success();
}

// RISC-V's subtarget reports fatal errors (RISCVBaseInfo.cpp) for a CPU and features that don't
// make a valid ISA for the triple: an XLEN other than the triple's ("RV64 target requires an RV64
// CPU"; also for CPUs only for tuning, like "rocket", which make neither), both ("RV32 and RV64
// can't be combined"), and extensions that RISCVISAInfo rejects together or for that XLEN
// ("'xqci' is only supported for 'rv32'"). DescribeTarget doesn't make a subtarget, so it
// answers for them.
Error checkRISCVISA(const ResolvedTarget &RT) {
  const Triple &TT = RT.TheTriple;
  if (!TT.isRISCV())
    return Error::success();
  std::unique_ptr<MCSubtargetInfo> STI = subtarget(RT);
  if (!STI)
    return Error::success();
  bool RV32 = STI->checkFeatures("+32bit"), RV64 = STI->checkFeatures("+64bit");
  if (RV32 == RV64 || RV64 != TT.isArch64Bit())
    return knownFatalError("a RISC-V CPU and features of another XLEN than the triple's");
  std::vector<std::string> Extensions;
  const FeatureBitset &Bits = STI->getFeatureBits();
  for (const SubtargetFeatureKV &F : STI->getAllProcessorFeatures())
    if (Bits[F.Value] && RISCVISAInfo::isSupportedExtensionFeature(F.key()))
      Extensions.push_back(std::string("+") + F.key());
  auto ISA = RISCVISAInfo::parseFeatures(RV64 ? 64 : 32, Extensions);
  if (!ISA)
    return knownFatalError(
      formatv("a RISC-V ISA that isn't valid ({0})", toString(ISA.takeError())));
  return Error::success();
}

} // namespace

Error avoidFatalTargetSpec(const ResolvedTarget &RT) {
  const Triple &TT = RT.TheTriple;
  // Windows on ARM is Thumb only. LLVM disables ARM mode there, so an ARM-mode function without a
  // prologue gets a codegen_failure ("uses ARM instructions, but the target does not support ARM
  // mode execution"), but one with a prologue a fatal error ("No SEH Opcode for instruction
  // STMDB_UPD"); big-endian Thumb fails to lower a global's address instead ("unsupported library
  // call operation").
  if ((TT.getArch() == Triple::arm || TT.getArch() == Triple::armeb ||
       TT.getArch() == Triple::thumbeb) &&
      TT.isOSWindows())
    return knownFatalError(formatv("ARM mode or big-endian ARM on Windows ('{0}')", TT.str()));
  // "cannot create AIX PPC Assembly Printer for a little-endian target".
  if (TT.isPPC() && TT.isOSAIX() && TT.isLittleEndian())
    return knownFatalError(formatv("little-endian AIX ('{0}')", TT.str()));
  if (Error E = checkAMDGPU(RT))
    return E;
  return checkRISCVISA(RT);
}

Error avoidFatalABI(const ResolvedTarget &RT, StringRef ABIName) {
  const Triple &TT = RT.TheTriple;
  // "64-bit code requested on a subtarget that doesn't support it!"
  if (TT.isMIPS32() && (ABIName.starts_with("n32") || ABIName.starts_with("n64")))
    return knownFatalError(formatv("MIPS's 64-bit ABI '{0}' on '{1}'", ABIName, TT.str()));
  if (!TT.isRISCV())
    return Error::success();
  // CHERI's ABIs: "Don't know how to lower this ABI".
  if (ABIName.starts_with("il32pc64") || ABIName.starts_with("l64pc128") || ABIName == "cheriot")
    return knownFatalError(formatv("RISC-V's CHERI ABI '{0}'", ABIName));
  // "ILP32E cannot be used with the D ISA extension"; and ILP32E is RV32E's only ABI (LLVM
  // ignores others with a warning).
  if (TT.isRISCV32()) {
    std::unique_ptr<MCSubtargetInfo> STI = subtarget(RT);
    if (STI && STI->checkFeatures("+d") && (ABIName == "ilp32e" || STI->checkFeatures("+e")))
      return knownFatalError("the ILP32E ABI with RISC-V's D extension");
  }
  return Error::success();
}

Error avoidFatalModels(const ResolvedTarget &RT, std::optional<Reloc::Model> RM,
                       std::optional<CodeModel::Model> CM) {
  const Triple &TT = RT.TheTriple;
  // PPCTargetMachine.cpp: "invalid relocation model, AIX only supports PIC".
  if (RM && TT.isOSAIX() && *RM != Reloc::PIC_)
    return knownFatalError(formatv("a relocation model other than PIC on AIX ('{0}')", TT.str()));
  // MSP430 fails to select loads from position-independent jump tables ("Cannot select").
  if (RM == Reloc::PIC_ && TT.getArch() == Triple::msp430)
    return knownFatalError("the PIC relocation model on MSP430");
  if (!CM)
    return Error::success();
  auto Fatal = [&] {
    static constexpr StringRef Names[] = {"tiny", "small", "kernel", "medium", "large"};
    return knownFatalError(formatv("the {0} code model on '{1}'", Names[*CM], TT.str()));
  };
  bool Tiny = *CM == CodeModel::Tiny, Kernel = *CM == CodeModel::Kernel,
       Medium = *CM == CodeModel::Medium, Large = *CM == CodeModel::Large;
  // Each target's TargetMachine.cpp, mostly with getEffectiveCodeModel in
  // CodeGenTargetMachineImpl.h ("Target does not support the tiny CodeModel"), except:
  if (TT.isAArch64())
    // "tiny code model is only supported on ELF", "Only small, tiny and large code models are
    // allowed on AArch64"; and, with TLS other than local-exec in the large model, "ELF TLS only
    // supported in small memory model or in local exec TLS model" (which no stand-in has).
    return (Tiny && !TT.isOSBinFormatELF()) || Kernel || Medium ? Fatal() : Error::success();
  if (TT.isX86())
    // "target does not support the tiny CodeModel"; and x32 fails to select calls in the large
    // model ("Cannot select: ... X86ISD::CALL").
    return Tiny || (Large && TT.isX32()) ? Fatal() : Error::success();
  if (TT.isPPC())
    // And PPCISelDAGToDAG.cpp, for TOC accesses: "Medium code model is not supported on AIX."
    return Tiny || Kernel || (Medium && TT.isOSAIX()) ? Fatal() : Error::success();
  if (TT.isLoongArch())
    // "Only small, medium and large code models are allowed on LoongArch", "Large code model
    // requires LA64".
    return Tiny || Kernel || (Large && !TT.isArch64Bit()) ? Fatal() : Error::success();
  if (TT.getArch() == Triple::xcore)
    // "Target only supports CodeModel Small or Large".
    return Large || *CM == CodeModel::Small ? Error::success() : Fatal();
  return Tiny || Kernel ? Fatal() : Error::success();
}

} // namespace coop::fuzzing
