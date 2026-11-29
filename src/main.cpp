// Process setup: LLVM's initialization, protection of the response stream, and the choice between
// serving requests (the normal case) and the benchmark.

#include "bench.h"
#include "protocol.h"
#include "server.h"

#include "llvm/Support/CommandLine.h"
#include "llvm/Support/ErrorHandling.h"
#include "llvm/Support/InitLLVM.h"
#include "llvm/Support/TargetSelect.h"
#include "llvm/Support/WithColor.h"
#include "llvm/Support/raw_ostream.h"

#include <cerrno>
#include <csignal>
#include <cstring>

#include <fcntl.h>
#include <unistd.h>

using namespace llvm;

namespace {

cl::opt<unsigned> BenchRuns(
  "coop-bench",
  cl::desc("Instead of serving requests, optimize and compile the module on stdin this many "
           "times, printing timings"),
  cl::init(0));

// Makes a private duplicate of stdout for responses, then points file descriptor 1 at stderr, so
// whatever LLVM (or anything else) prints to stdout lands on stderr instead of corrupting the
// response stream. Returns the private descriptor, or -1 on failure (with errno set).
int protectStdout() {
  int ResponseFd = ::fcntl(STDOUT_FILENO, F_DUPFD_CLOEXEC, 3);
  if (ResponseFd < 0)
    return -1;
  if (::dup2(STDERR_FILENO, STDOUT_FILENO) < 0) {
    int Saved = errno;
    ::close(ResponseFd);
    errno = Saved;
    return -1;
  }
  return ResponseFd;
}

void writeStderr(const char *Text) {
  size_t Length = std::strlen(Text);
  while (Length != 0) {
    ssize_t Put = ::write(STDERR_FILENO, Text, Length);
    if (Put < 0) {
      if (errno == EINTR)
        continue;
      return;
    }
    Text += Put;
    Length -= static_cast<size_t>(Put);
  }
}

// Fatal usage errors (bad input that LLVM can't handle) exit with a status of their own; fatal
// internal errors return to LLVM, which aborts with a stack trace, just as a failed assertion
// does. Raw ostreams can report fatal errors themselves, so this writes to stderr directly.
void handleFatalError(void *, const char *Reason, bool GenCrashDiag) {
  writeStderr("LLVM ERROR: ");
  writeStderr(Reason);
  writeStderr("\n");
  if (!GenCrashDiag)
    ::_exit(coop::ExitFatalError);
}

} // namespace

// Defaults for the UBSan runtime of the test build (other builds ignore this): stack traces, and
// an exit status of its own for a report.
extern "C" const char *__ubsan_default_options() { return "print_stacktrace=1:exitcode=4"; }

int main(int argc, char **argv) {
  // coop ignores SIGPIPE instead (below), so that a client closing its end of stdout makes a
  // write fail, which ends the request loop.
  InitLLVM X(argc, argv, /*InstallPipeSignalExitHandler=*/false);

  int ResponseFd = protectStdout();
  if (ResponseFd < 0) {
    WithColor::error(errs(), "coop") << "can't set up stdout: " << std::strerror(errno) << "\n";
    return coop::ExitStartupFailure;
  }
  std::signal(SIGPIPE, SIG_IGN);
  install_fatal_error_handler(handleFatalError);

  InitializeAllTargetInfos();
  InitializeAllTargets();
  InitializeAllTargetMCs();
  InitializeAllAsmPrinters();
  InitializeAllAsmParsers();
  cl::ParseCommandLineOptions(
    argc, argv,
    "coop: Codegen Out Of Process\n\n"
    "  Answers requests on stdin with responses on stdout (see docs/protocol.md); its options\n"
    "  are LLVM's own, which apply to every request.\n");

  if (BenchRuns != 0)
    return coop::runBenchmark(BenchRuns);
  return coop::serve(STDIN_FILENO, ResponseFd);
}
