#include "options.h"

#include "llvm/ADT/ArrayRef.h"
#include "llvm/ADT/SmallVector.h"
#include "llvm/ADT/StringRef.h"
#include "llvm/Support/Allocator.h"
#include "llvm/Support/CommandLine.h"
#include "llvm/Support/Error.h"
#include "llvm/TargetParser/Host.h"
#include "llvm/TargetParser/Triple.h"

#include <string>

using namespace llvm;

namespace coop {

namespace {

struct MutableOption {
  StringLiteral Name;
  cl::Option *Opt = nullptr; // Null if this LLVM doesn't have the option.
  SmallVector<std::string, 1> Values; // From coop's command line, in order.
};

// The options, and why each is here:
// - spirv-ext: SPIRVSubtarget's constructor adds the extensions of the triple's vendor to it
//   (Intel's), or replaces it with every extension valid for the triple (AMD's), which would
//   change what later requests for SPIR-V may use (and make some of them fail with a fatal error,
//   "Unable to meet SPIR-V requirements for this target").
MutableOption MutableOptions[] = {{"spirv-ext", nullptr, {}}};
bool Found = false;

void findOptions() {
  if (Found)
    return;
  Found = true;
  auto &Registered = cl::getRegisteredOptions();
  for (MutableOption &M : MutableOptions) {
    auto It = Registered.find(M.Name);
    if (It != Registered.end())
      M.Opt = It->second;
  }
}

} // namespace

void recordMutableOptions(int Argc, const char *const *Argv) {
  findOptions();
  // Expand response files the way cl::ParseCommandLineOptions did; it has reported any errors.
  SmallVector<const char *, 16> Args(Argv, Argv + Argc);
  BumpPtrAllocator Allocator;
  cl::ExpansionContext Expansion(Allocator, Triple(sys::getProcessTriple()).isOSWindows()
                                              ? cl::TokenizeWindowsCommandLine
                                              : cl::TokenizeGNUCommandLine);
  consumeError(Expansion.expandResponseFiles(Args));
  for (size_t I = 1; I < Args.size(); ++I) {
    StringRef Arg = Args[I];
    if (Arg == "--")
      break;
    if (!Arg.consume_front("-"))
      continue;
    Arg.consume_front("-");
    for (MutableOption &M : MutableOptions) {
      if (!M.Opt)
        continue;
      StringRef Rest = Arg;
      if (!Rest.consume_front(M.Name))
        continue;
      if (Rest.consume_front("="))
        M.Values.emplace_back(Rest);
      else if (Rest.empty() && I + 1 < Args.size())
        M.Values.emplace_back(Args[++I]);
    }
  }
}

void restoreMutableOptions() {
  findOptions();
  for (MutableOption &M : MutableOptions) {
    if (!M.Opt)
      continue;
    M.Opt->reset();
    // These values were accepted on the command line, so they're accepted again.
    for (const std::string &Value : M.Values)
      M.Opt->addOccurrence(/*pos=*/0, M.Name, Value);
  }
}

} // namespace coop
