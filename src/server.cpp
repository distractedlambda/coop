#include "server.h"

#include "options.h"
#include "protocol.h"
#include "wire.h"

#include "llvm/ADT/SmallVector.h"
#include "llvm/Support/CommandLine.h"
#include "llvm/Support/ErrorHandling.h"
#include "llvm/Support/FormatVariadic.h"
#include "llvm/Support/WithColor.h"
#include "llvm/Support/raw_ostream.h"

#include <climits>
#include <cstdio>
#include <cstdlib>
#include <string>
#include <vector>

using namespace llvm;

namespace coop {

namespace {

// Ways to misbehave on purpose while handling a request, so the tests can check how failures are
// reported and that stdout stays clean.
enum class TestHook { None, Stdout, FatalError, Abort, UBSan };

cl::opt<TestHook> TestHookOpt(
  "coop-test-hook", cl::desc("Misbehave while handling every request (for coop's tests)"),
  cl::Hidden, cl::init(TestHook::None),
  cl::values(
    clEnumValN(TestHook::None, "none", "Behave"),
    clEnumValN(TestHook::Stdout, "stdout", "Print to stdout with C stdio and llvm::outs()"),
    clEnumValN(TestHook::FatalError, "fatal-error", "Call reportFatalUsageError"),
    clEnumValN(TestHook::Abort, "abort", "Call abort, like a failed assertion"),
    clEnumValN(TestHook::UBSan, "ubsan", "Overflow a signed integer")));

void runTestHook() {
  switch (TestHookOpt) {
  case TestHook::None:
    break;
  case TestHook::Stdout:
    std::fputs("coop-test-hook: C stdio\n", stdout);
    std::fflush(stdout);
    outs() << "coop-test-hook: llvm::outs()\n";
    outs().flush();
    break;
  case TestHook::FatalError:
    reportFatalUsageError("coop-test-hook: fatal error");
  case TestHook::Abort:
    std::abort();
  case TestHook::UBSan: {
    volatile int Max = INT_MAX;
    volatile int Sum = Max + 1;
    (void)Sum;
    break;
  }
  }
}

// Decodes and carries out one request, writing the fields of an ok response to Result.
Error handleRequest(StringRef Body, wire::Writer &Result, std::vector<Diagnostic> &Diags) {
  wire::Reader Request(Body);
  uint8_t Kind = Request.u8();
  if (Request.failed())
    return requestError(ErrorCode::MalformedRequest, "malformed request: empty body");

  Handler H;
  switch (Kind) {
  case static_cast<uint8_t>(RequestKind::Info):
    H = handleInfo;
    break;
  case static_cast<uint8_t>(RequestKind::ListTargets):
    H = handleListTargets;
    break;
  case static_cast<uint8_t>(RequestKind::DescribeTarget):
    H = handleDescribeTarget;
    break;
  case static_cast<uint8_t>(RequestKind::Optimize):
    H = handleOptimize;
    break;
  case static_cast<uint8_t>(RequestKind::Compile):
    H = handleCompile;
    break;
  default:
    return requestError(ErrorCode::UnknownRequestKind, formatv("unknown request kind {0}", Kind));
  }

  RequestContext Ctx{Request, Result, Diags};
  if (Error E = H(Ctx))
    return E;
  if (Result.failed())
    return requestError(ErrorCode::ResponseTooLarge,
                        "response too large: a length or count doesn't fit in a u32");
  return Error::success();
}

void writeErrorPayload(SmallVectorImpl<char> &Payload, ErrorCode Code, StringRef Message) {
  Payload.clear();
  wire::Writer W(Payload);
  W.u8(static_cast<uint8_t>(Code));
  W.string(Message);
}

// Writes a response's status and diagnostics; returns false if they don't fit.
bool writeHead(SmallVectorImpl<char> &Head, Status S, ArrayRef<Diagnostic> Diags) {
  Head.clear();
  wire::Writer W(Head);
  W.u8(static_cast<uint8_t>(S));
  W.listCount(Diags.size());
  for (const Diagnostic &D : Diags) {
    W.u8(static_cast<uint8_t>(D.Sev));
    W.string(D.Message);
  }
  return !W.failed();
}

} // namespace

void respond(StringRef Body, SmallVectorImpl<char> &Head, SmallVectorImpl<char> &Payload,
             std::vector<Diagnostic> &Diags) {
  restoreMutableOptions();
  Payload.clear();
  Diags.clear();
  Status S = Status::Ok;
  {
    wire::Writer Result(Payload);
    Error E = handleRequest(Body, Result, Diags);
    if (E) {
      S = Status::Error;
      handleAllErrors(
        std::move(E),
        [&](const RequestError &RE) { writeErrorPayload(Payload, RE.code(), RE.text()); },
        [&](const ErrorInfoBase &EI) {
          writeErrorPayload(Payload, ErrorCode::InternalError, EI.message());
        });
    }
  }

  if (!writeHead(Head, S, Diags) || Head.size() + Payload.size() > wire::MaxFrameLength) {
    // Drop the diagnostics, which may be what's too large.
    std::string Message =
      formatv("response too large ({0} bytes)", Head.size() + Payload.size()).str();
    writeHead(Head, Status::Error, {});
    writeErrorPayload(Payload, ErrorCode::ResponseTooLarge, Message);
  }
}

int serve(int InFd, int OutFd) {
  SmallVector<char, 0> Body;
  SmallVector<char, 0> Payload;
  SmallVector<char, 256> Head;
  std::vector<Diagnostic> Diags;

  for (;;) {
    Expected<bool> Got = wire::readFrame(InFd, Body);
    if (!Got) {
      WithColor::error(errs(), "coop") << toString(Got.takeError()) << "\n";
      return ExitStreamFailure;
    }
    if (!*Got)
      return ExitEof;

    runTestHook();

    respond(StringRef(Body.data(), Body.size()), Head, Payload, Diags);

    if (Error E = wire::writeFrame(OutFd, {StringRef(Head.data(), Head.size()),
                                           StringRef(Payload.data(), Payload.size())})) {
      WithColor::error(errs(), "coop") << toString(std::move(E)) << "\n";
      return ExitStreamFailure;
    }

    // Give the memory of a large request or response back, rather than holding on to it for
    // the rest of the process's life.
    constexpr size_t KeepCapacity = size_t(16) << 20;
    if (Body.capacity() > KeepCapacity)
      Body = SmallVector<char, 0>();
    if (Payload.capacity() > KeepCapacity)
      Payload = SmallVector<char, 0>();
  }
}

} // namespace coop
