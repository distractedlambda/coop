#include "target.h"

#include "fuzzing.h"
#include "protocol.h"

#include "llvm/ADT/StringMap.h"
#include "llvm/ADT/SmallVector.h"
#include "llvm/MC/MCSubtargetInfo.h"
#include "llvm/IR/Module.h"
#include "llvm/MC/TargetRegistry.h"
#include "llvm/Support/FormatVariadic.h"
#include "llvm/Target/TargetMachine.h"
#include "llvm/Target/TargetOptions.h"
#include "llvm/TargetParser/ARMTargetParser.h"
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

// LLVM's triple parser takes any architecture name that starts with "arm" or "thumb" as ARM or
// Thumb (e.g., "armv1x86_64" or "armq"), and its code generator then quietly compiles for a
// subtarget without a CPU or any features; ARM's target parser is what knows the names.
Error checkARMArchName(const Triple &TT) {
  if (!TT.isARM() && !TT.isThumb())
    return Error::success();
  StringRef Name = TT.getArchName();
  // The plain names are valid, but the ARM target parser doesn't know them.
  if (!is_contained({"arm", "armeb", "thumb", "thumbeb"}, Name) &&
      ARM::parseArch(Name) == ARM::ArchKind::INVALID)
    return requestError(ErrorCode::InvalidTargetSpec,
                        formatv("'{0}' isn't an ARM architecture", Name));
  return Error::success();
}

// Whether LLVM can target a triple's combination of architecture, operating system, and object
// format, as far as needed to keep it from asserting, crashing, or quietly producing something
// else for one it can't. A triple can name an object format of its own (e.g.,
// "x86_64-pc-windows-elf"), which LLVM accepts for any target, but most targets assume their
// operating system's. So only the default format is supported, and those others that worked and
// that are in use. Of the 2,955 triples this rejected in a sweep of 48 architecture names, 11
// operating systems, and 9 object formats, a release build without the check crashed (SIGSEGV or
// SIGBUS) for 1,687, and compiled 388 without an error for an object file, assembly, or both; the
// other 880 are fatal errors or error responses, which the rule rejects too rather than growing
// complicated enough to tell them apart.
bool supportsTriple(const Triple &TT) {
  // LLVM compiles big-endian ARM for Darwin quietly (the test build asserts that it can't), and
  // crashes compiling PowerPC for Darwin, which it no longer supports.
  bool BigEndianARM = TT.getArch() == Triple::armeb || TT.getArch() == Triple::thumbeb;
  if ((BigEndianARM || TT.isPPC()) && TT.isOSDarwin())
    return false;

  // The format is the default one unless the environment names another.
  StringRef Format = Triple::getObjectFormatTypeName(TT.getObjectFormat());
  StringRef Environment = TT.getEnvironmentName();
  if (Format.empty() || !Environment.consume_back(Format))
    return true;
  Environment.consume_back("-");
  Triple Default(TT.getArchName(), TT.getVendorName(), TT.getOSName(), Environment);
  if (Default.getObjectFormat() == TT.getObjectFormat())
    return true;
  switch (TT.getObjectFormat()) {
  case Triple::ELF:
    // E.g., for JIT compilers on Windows and macOS.
    return TT.isX86() || TT.isAArch64();
  case Triple::MachO:
    // E.g., for Apple's embedded processors.
    return TT.isARM() || TT.isThumb() ||
           (TT.isAArch64() && TT.getArch() != Triple::aarch64_be);
  default:
    return false;
  }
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
  if (!supportsTriple(RT.TheTriple))
    return requestError(ErrorCode::Unsupported,
                        formatv("LLVM 23 can't target '{0}'", RT.TheTriple.str()));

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
  if (Error E = checkARMArchName(RT.TheTriple))
    return std::move(E);
#ifdef COOP_FUZZING
  if (Error E = fuzzing::avoidFatalTargetSpec(RT))
    return std::move(E);
#endif
  return RT;
}

namespace {

StringRef relocModelName(Reloc::Model RM) {
  switch (RM) {
  case Reloc::Static:
    return "static";
  case Reloc::PIC_:
    return "pic";
  case Reloc::DynamicNoPIC:
    return "dynamic-no-pic";
  case Reloc::ROPI:
    return "ropi";
  case Reloc::RWPI:
    return "rwpi";
  case Reloc::ROPI_RWPI:
    return "ropi-rwpi";
  }
  return "unknown";
}

StringRef codeModelName(CodeModel::Model CM) {
  switch (CM) {
  case CodeModel::Tiny:
    return "tiny";
  case CodeModel::Small:
    return "small";
  case CodeModel::Kernel:
    return "kernel";
  case CodeModel::Medium:
    return "medium";
  case CodeModel::Large:
    return "large";
  }
  return "unknown";
}

// Whether a target supports a relocation model, as far as needed to keep LLVM from reporting a
// fatal error (or asserting) for one it doesn't. Most targets treat the models they don't know as
// one they do. ROPI and RWPI exist only on ARM (clang refuses them elsewhere, too), and only for
// ELF: ARMTargetMachine.cpp asserts as much, and without assertions LLVM quietly compiles them for
// Mach-O and COFF.
bool supportsRelocModel(const Triple &TT, Reloc::Model RM) {
  if (RM == Reloc::ROPI || RM == Reloc::RWPI || RM == Reloc::ROPI_RWPI)
    return (TT.isARM() || TT.isThumb()) && TT.isOSBinFormatELF();
  // PPCTargetMachine.cpp.
  if (TT.isOSAIX())
    return RM == Reloc::PIC_;
  return true;
}

// Whether a target supports a code model. LLVM reports a fatal error for (or, on M68k, doesn't
// handle) one that it doesn't; each target decides for itself in its TargetMachine.cpp, mostly
// with getEffectiveCodeModel in CodeGenTargetMachineImpl.h, which rejects tiny and kernel. A few
// models that targets accept fail assertions during code generation, and are rejected here too
// (found by compiling a small module for every architecture with every model).
bool supportsCodeModel(const Triple &TT, CodeModel::Model CM) {
  switch (TT.getArch()) {
  case Triple::aarch64:
  case Triple::aarch64_be:
  case Triple::aarch64_32:
    return CM == CodeModel::Small || CM == CodeModel::Large ||
           (CM == CodeModel::Tiny && TT.isOSBinFormatELF());
  case Triple::x86:
    // X86ISelLoweringCall.cpp asserts that the large model is only for 64-bit code.
    return CM != CodeModel::Tiny && CM != CodeModel::Large;
  case Triple::x86_64:
    return CM != CodeModel::Tiny;
  case Triple::ppc:
  case Triple::ppcle:
  case Triple::ppc64:
  case Triple::ppc64le:
    if (CM == CodeModel::Tiny || CM == CodeModel::Kernel)
      return false;
    // AIX has no medium model (PPCISelLowering.cpp), and PPCISelDAGToDAG.cpp asserts that 32-bit
    // ELF code has only the small one.
    if (TT.isOSAIX())
      return CM != CodeModel::Medium;
    return TT.isArch64Bit() || CM == CodeModel::Small;
  case Triple::loongarch32:
  case Triple::loongarch64:
    return CM == CodeModel::Small || CM == CodeModel::Medium ||
           (CM == CodeModel::Large && TT.isArch64Bit());
  case Triple::m68k:
    return CM != CodeModel::Kernel;
  case Triple::xcore:
    return CM == CodeModel::Small || CM == CodeModel::Large;
  default:
    return CM != CodeModel::Tiny && CM != CodeModel::Kernel;
  }
}

// Whether a target has an ABI, as far as needed to keep LLVM from asserting for one it doesn't
// (each target's TargetMachine.cpp and TargetParser/TargetDataLayout.cpp, which accept prefixes
// for some), which without assertions quietly compiles for some default ABI. The other targets
// ignore the ABI name, or warn on stderr about one they don't know.
bool supportsABI(const Triple &TT, StringRef Name) {
  if (Name.empty())
    return true;
  if (TT.isARM() || TT.isThumb())
    return Name.starts_with("aapcs") || Name.starts_with("apcs");
  if (TT.isMIPS())
    return TT.isABIN32() || Name.starts_with("o32") || Name.starts_with("n32") ||
           Name.starts_with("n64");
  if (TT.isPPC())
    return Name.starts_with("elfv1") || Name.starts_with("elfv2");
  if (TT.isRISCV())
    // The names that RISCVABI::getTargetABI in RISCVBaseInfo.cpp knows, CHERI's included (for
    // which code generation reports a fatal error). The ones for the other register width are
    // ignored with a warning.
    return is_contained({"ilp32", "ilp32f", "ilp32d", "ilp32e", "il32pc64", "il32pc64f",
                         "il32pc64d", "il32pc64e", "lp64", "lp64f", "lp64d", "lp64e", "l64pc128",
                         "l64pc128f", "l64pc128d", "cheriot"},
                        Name);
  return true;
}

} // namespace

Expected<std::unique_ptr<TargetMachine>>
createTargetMachine(const ResolvedTarget &RT, const TargetOptions &Options,
                    std::optional<Reloc::Model> RM, std::optional<CodeModel::Model> CM,
                    CodeGenOptLevel OL) {
  const Target &T = *RT.TheTarget;
  if (!T.hasTargetMachine())
    return requestError(ErrorCode::Unsupported,
                        formatv("target {0} has no code generator", T.getName()));
  if (RM && !supportsRelocModel(RT.TheTriple, *RM))
    return requestError(ErrorCode::Unsupported,
                        formatv("'{0}' doesn't support the {1} relocation model",
                                RT.TheTriple.str(), relocModelName(*RM)));
  if (CM && !supportsCodeModel(RT.TheTriple, *CM))
    return requestError(ErrorCode::Unsupported,
                        formatv("'{0}' doesn't support the {1} code model", RT.TheTriple.str(),
                                codeModelName(*CM)));
  std::unique_ptr<TargetMachine> TM(
    T.createTargetMachine(RT.TheTriple, RT.CPU, RT.Features, Options, RM, CM, OL));
  if (!TM)
    return requestError(ErrorCode::Unsupported,
                        formatv("target {0} can't make a target machine for '{1}'", T.getName(),
                                RT.TheTriple.str()));
  return std::move(TM);
}

Expected<std::unique_ptr<TargetMachine>>
createTargetMachineForModule(const ResolvedTarget &RT, Module &M, const MachineOptions &Options) {
  const Triple &TT = RT.TheTriple;
  TargetOptions TO;
  // What llc and clang do by default (see codegen::InitTargetOptionsFromCodeGenFlags), where it
  // differs from TargetOptions' own defaults: .init_array rather than the long-obsolete .ctors
  // (which musl, for one, doesn't run), and the triple's defaults for data sections and TLS.
  TO.UseInitArray = true;
  TO.FunctionSections = Options.FunctionSections.value_or(false);
  TO.DataSections = Options.DataSections.value_or(TT.hasDefaultDataSections());
  TO.EmulatedTLS = TT.hasDefaultEmulatedTLS();
  TO.EnableTLSDESC = TT.hasDefaultTLSDESC();
  TO.MCOptions.AsmVerbose = true;

  // As LLVM's LTO does it (createTargetMachine in LTOBackend.cpp).
  std::optional<Reloc::Model> RM = Options.RelocModel;
  if (!RM && M.getModuleFlag("PIC Level"))
    RM = M.getPICLevel() == PICLevel::NotPIC ? Reloc::Static : Reloc::PIC_;
  std::optional<CodeModel::Model> CM = Options.CodeModel;
  if (!CM)
    CM = M.getCodeModel();
  TO.MCOptions.ABIName = M.getTargetABIFromMD().str();
  if (!supportsABI(TT, TO.MCOptions.ABIName))
    return requestError(ErrorCode::Unsupported,
                        formatv("'{0}' has no ABI '{1}' (the module's \"target-abi\" flag)",
                                TT.str(), TO.MCOptions.ABIName));

#ifdef COOP_FUZZING
  if (Error E = fuzzing::avoidFatalABI(RT, TO.MCOptions.ABIName))
    return std::move(E);
#endif

  Expected<std::unique_ptr<TargetMachine>> TM =
    createTargetMachine(RT, TO, RM, CM, Options.OptLevel);
  if (!TM)
    return TM.takeError();
  if (std::optional<uint64_t> Threshold = M.getLargeDataThreshold())
    (*TM)->setLargeDataThreshold(*Threshold);
  return TM;
}

} // namespace coop
