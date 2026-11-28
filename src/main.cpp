// Skeleton of coop, standing in until the protocol exists (PLAN.md, session 2). It links in
// roughly everything the real coop will (every target, the new pass manager's pipelines, codegen,
// the IR parser and linker), and doubles as a benchmark for comparing builds:
//
// It reads stdin until EOF; if that yields anything, it's a module (bitcode or textual IR), and
// otherwise a small built-in module is used. Then, -coop-repeat times (default 1), it parses the
// module into a fresh context, runs `default<O2>` over it, and compiles it to an object file for
// the module's triple (default: the default target triple), printing timings to stderr.
//
// Like the real coop will, it hands its own command-line arguments to LLVM's cl::opt parser.

#include "llvm/Analysis/CGSCCPassManager.h"
#include "llvm/Analysis/LoopAnalysisManager.h"
#include "llvm/IR/LLVMContext.h"
#include "llvm/IR/LegacyPassManager.h"
#include "llvm/IR/Module.h"
#include "llvm/IR/PassManager.h"
#include "llvm/IR/Verifier.h"
#include "llvm/IRReader/IRReader.h"
#include "llvm/Linker/Linker.h"
#include "llvm/MC/TargetRegistry.h"
#include "llvm/Passes/PassBuilder.h"
#include "llvm/Support/CommandLine.h"
#include "llvm/Support/InitLLVM.h"
#include "llvm/Support/MemoryBuffer.h"
#include "llvm/Support/SourceMgr.h"
#include "llvm/Support/TargetSelect.h"
#include "llvm/Support/raw_ostream.h"
#include "llvm/Target/TargetMachine.h"
#include "llvm/TargetParser/Host.h"
#include "llvm/TargetParser/Triple.h"

#include <cerrno>
#include <chrono>
#include <memory>
#include <optional>
#include <string>

#include <sys/resource.h>
#include <unistd.h>

using namespace llvm;

namespace {

cl::opt<unsigned> Repeat(
  "coop-repeat", cl::desc("How many times the skeleton optimizes and compiles its module"),
  cl::init(1));

constexpr char BuiltinModule[] = R"(
define i64 @sum(ptr %p, i64 %n) {
entry:
  br label %loop
loop:
  %i = phi i64 [ 0, %entry ], [ %i.next, %loop ]
  %acc = phi i64 [ 0, %entry ], [ %acc.next, %loop ]
  %elt.ptr = getelementptr inbounds i64, ptr %p, i64 %i
  %elt = load i64, ptr %elt.ptr
  %acc.next = add i64 %acc, %elt
  %i.next = add nuw i64 %i, 1
  %done = icmp eq i64 %i.next, %n
  br i1 %done, label %exit, label %loop
exit:
  ret i64 %acc.next
}
)";

// Reads all of stdin, with plain read() calls on the raw descriptor.
std::optional<std::string> readStdin() {
  std::string Data;
  char Chunk[1 << 16];
  for (;;) {
    ssize_t N = ::read(STDIN_FILENO, Chunk, sizeof Chunk);
    if (N == 0)
      return Data;
    if (N < 0) {
      if (errno == EINTR)
        continue;
      return std::nullopt;
    }
    Data.append(Chunk, static_cast<size_t>(N));
  }
}

double secondsSince(std::chrono::steady_clock::time_point Start) {
  return std::chrono::duration<double>(std::chrono::steady_clock::now() - Start).count();
}

// Parses, optimizes, and compiles the module once; returns false on failure.
bool runOnce(StringRef Input, size_t &ObjectSize) {
  auto Start = std::chrono::steady_clock::now();

  LLVMContext Context;
  SMDiagnostic Diag;
  std::unique_ptr<Module> M =
    parseIR(MemoryBufferRef(Input, "<stdin>"), Diag, Context);
  if (!M) {
    Diag.print("coop", errs());
    return false;
  }
  // Stands in for linking a request's secondary modules into its primary one.
  auto Secondary = std::make_unique<Module>("empty", Context);
  Secondary->setTargetTriple(M->getTargetTriple());
  Secondary->setDataLayout(M->getDataLayout());
  if (Linker::linkModules(*M, std::move(Secondary)))
    return false;
  if (verifyModule(*M, &errs()))
    return false;

  Triple TT = M->getTargetTriple();
  if (TT.str().empty()) {
    TT = Triple(sys::getDefaultTargetTriple());
    M->setTargetTriple(TT);
  }
  std::string LookupError;
  const Target *T = TargetRegistry::lookupTarget(TT, LookupError);
  if (!T) {
    errs() << "coop: " << LookupError << "\n";
    return false;
  }
  std::unique_ptr<TargetMachine> TM(
    T->createTargetMachine(TT, "", "", TargetOptions(), std::nullopt));
  if (M->getDataLayout().isDefault())
    M->setDataLayout(TM->createDataLayout());
  double ParseTime = secondsSince(Start);

  Start = std::chrono::steady_clock::now();
  {
    LoopAnalysisManager LAM;
    FunctionAnalysisManager FAM;
    CGSCCAnalysisManager CGAM;
    ModuleAnalysisManager MAM;
    PassBuilder PB(TM.get());
    PB.registerModuleAnalyses(MAM);
    PB.registerCGSCCAnalyses(CGAM);
    PB.registerFunctionAnalyses(FAM);
    PB.registerLoopAnalyses(LAM);
    PB.crossRegisterProxies(LAM, FAM, CGAM, MAM);
    ModulePassManager MPM;
    if (Error Err = PB.parsePassPipeline(MPM, "default<O2>")) {
      errs() << "coop: " << toString(std::move(Err)) << "\n";
      return false;
    }
    MPM.run(*M, MAM);
  }
  double OptimizeTime = secondsSince(Start);

  Start = std::chrono::steady_clock::now();
  SmallVector<char, 0> Object;
  {
    raw_svector_ostream OS(Object);
    legacy::PassManager PM;
    if (TM->addPassesToEmitFile(PM, OS, nullptr, CodeGenFileType::ObjectFile)) {
      errs() << "coop: " << TT.str() << " can't emit object files\n";
      return false;
    }
    PM.run(*M);
  }
  double CompileTime = secondsSince(Start);

  ObjectSize = Object.size();
  errs() << format("coop: parse %.3f s, optimize %.3f s, compile %.3f s, object %zu bytes\n",
                   ParseTime, OptimizeTime, CompileTime, ObjectSize);
  return true;
}

} // namespace

int main(int argc, char **argv) {
  InitLLVM X(argc, argv);
  InitializeAllTargetInfos();
  InitializeAllTargets();
  InitializeAllTargetMCs();
  InitializeAllAsmPrinters();
  InitializeAllAsmParsers();
  cl::ParseCommandLineOptions(argc, argv, "coop (skeleton)\n");

  std::optional<std::string> Input = readStdin();
  if (!Input) {
    errs() << "coop: can't read stdin\n";
    return 1;
  }
  StringRef Module = Input->empty() ? StringRef(BuiltinModule) : StringRef(*Input);

  auto Start = std::chrono::steady_clock::now();
  size_t ObjectSize = 0;
  for (unsigned I = 0; I < Repeat; ++I)
    if (!runOnce(Module, ObjectSize))
      return 1;

  struct rusage Usage;
  getrusage(RUSAGE_SELF, &Usage);
  errs() << format("coop: %u run(s) in %.3f s, max RSS %ld KiB\n", unsigned(Repeat),
                   secondsSince(Start), Usage.ru_maxrss);
  return 0;
}
