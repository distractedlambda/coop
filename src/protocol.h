// The protocol's constants, its error type, and the interface between the request loop and the
// handlers of particular request kinds. docs/protocol.md is the authoritative description.

#ifndef COOP_PROTOCOL_H
#define COOP_PROTOCOL_H

#include "wire.h"

#include "llvm/Support/Error.h"

#include <cstdint>
#include <string>
#include <vector>

namespace coop {

constexpr uint32_t ProtocolVersion = 1;

enum class RequestKind : uint8_t {
  Info = 1,
  ListTargets = 2,
  DescribeTarget = 3,
  Optimize = 4,
  Compile = 5,
};

enum class Status : uint8_t {
  Ok = 0,
  Error = 1,
};

/// The same values as LLVM's DiagnosticSeverity.
enum class Severity : uint8_t {
  Error = 0,
  Warning = 1,
  Remark = 2,
  Note = 3,
};

enum class ErrorCode : uint8_t {
  MalformedRequest = 1,
  UnknownRequestKind = 2,
  ResponseTooLarge = 3,
  InvalidModule = 4,
  LinkFailure = 5,
  VerificationFailure = 6,
  UnknownTarget = 7,
  InvalidTargetSpec = 8,
  TargetMismatch = 9,
  InvalidPipeline = 10,
  CodegenFailure = 11,
  Unsupported = 12,
  OptimizationFailure = 13,
  InternalError = 255,
};

/// Object file formats, as DescribeTarget reports them.
enum class ObjectFormat : uint8_t {
  Unknown = 0,
  COFF = 1,
  DXContainer = 2,
  ELF = 3,
  GOFF = 4,
  MachO = 5,
  SPIRV = 6,
  Wasm = 7,
  XCOFF = 8,
};

/// Exit statuses of the coop process.
enum ExitStatus : int {
  ExitEof = 0,
  ExitStartupFailure = 1,
  ExitStreamFailure = 2,
  ExitFatalError = 3,
};

struct Diagnostic {
  Severity Sev;
  std::string Message;
};

/// The error a handler returns to produce an error response.
class RequestError : public llvm::ErrorInfo<RequestError> {
public:
  static char ID;

  RequestError(ErrorCode Code, std::string Message) : Code(Code), Message(std::move(Message)) {}

  ErrorCode code() const { return Code; }
  const std::string &text() const { return Message; }

  void log(llvm::raw_ostream &OS) const override;
  std::error_code convertToErrorCode() const override;

private:
  ErrorCode Code;
  std::string Message;
};

inline llvm::Error requestError(ErrorCode Code, const llvm::Twine &Message) {
  return llvm::make_error<RequestError>(Code, Message.str());
}

/// Checks that a request decoded completely; if not, returns a malformed_request error.
llvm::Error finishDecoding(wire::Reader &Request);

/// What a handler gets: the request's fields (after the kind byte), a writer for the fields of an
/// ok response, and a list to add diagnostics to. A handler decodes the whole request and calls
/// finishDecoding before doing anything else. If it returns an error, whatever it wrote to the
/// writer is discarded.
struct RequestContext {
  wire::Reader &Request;
  wire::Writer &Result;
  std::vector<Diagnostic> &Diagnostics;
};

using Handler = llvm::Error (*)(RequestContext &Ctx);

llvm::Error handleInfo(RequestContext &Ctx);
llvm::Error handleListTargets(RequestContext &Ctx);
llvm::Error handleDescribeTarget(RequestContext &Ctx);
llvm::Error handleOptimize(RequestContext &Ctx);
llvm::Error handleCompile(RequestContext &Ctx);

} // namespace coop

#endif // COOP_PROTOCOL_H
