// A libFuzzer target that hands its input to coop as a request's frame body and checks that the
// response is well-formed, as docs/protocol.md describes it. See fuzz/README.md.

#include "protocol.h"
#include "server.h"
#include "wire.h"

#include "llvm/ADT/SmallVector.h"
#include "llvm/ADT/StringRef.h"
#include "llvm/Support/TargetSelect.h"
#include "llvm/Support/raw_ostream.h"

#include <cstddef>
#include <cstdint>
#include <cstdlib>
#include <vector>

using namespace llvm;
using namespace coop;

namespace {

[[noreturn]] void malformedResponse(StringRef Why, StringRef Head, StringRef Payload) {
  errs() << "coop-fuzz: malformed response: " << Why << "\n";
  errs() << "head (" << Head.size() << " bytes), payload (" << Payload.size() << " bytes): ";
  errs().write_escaped(Payload.take_front(512)) << "\n";
  errs().flush();
  std::abort();
}

void strings(wire::Reader &R) {
  uint32_t N = R.listCount(4);
  for (uint32_t I = 0; I < N; ++I)
    R.string();
}

// Decodes an ok response's fields for a request of kind Kind.
void decodeResult(uint8_t Kind, wire::Reader &R) {
  switch (static_cast<RequestKind>(Kind)) {
  case RequestKind::Info:
    R.u32();
    for (int I = 0; I < 5; ++I)
      R.string();
    strings(R);
    break;
  case RequestKind::ListTargets: {
    uint32_t N = R.listCount(9);
    for (uint32_t I = 0; I < N; ++I) {
      R.string();
      R.string();
      R.boolean();
    }
    break;
  }
  case RequestKind::DescribeTarget: {
    R.string();
    R.string();
    R.enumValue(static_cast<uint8_t>(ObjectFormat::XCOFF), /*ZeroIsValid=*/true,
                "object format");
    R.string();
    R.u32();
    R.boolean();
    R.string();
    strings(R);
    strings(R);
    uint32_t N = R.listCount(8);
    for (uint32_t I = 0; I < N; ++I) {
      R.string();
      R.string();
    }
    break;
  }
  case RequestKind::Optimize:
    R.bytes();
    break;
  case RequestKind::Compile:
    R.bytes();
    if (R.optionTag())
      R.bytes();
    break;
  default:
    R.fail("an ok response to a request of an unknown kind");
  }
}

bool isErrorCode(uint8_t Code) {
  return (Code >= static_cast<uint8_t>(ErrorCode::MalformedRequest) &&
          Code <= static_cast<uint8_t>(ErrorCode::OptimizationFailure)) ||
         Code == static_cast<uint8_t>(ErrorCode::InternalError);
}

void checkResponse(StringRef Body, StringRef Head, StringRef Payload) {
  if (Head.size() + Payload.size() > wire::MaxFrameLength)
    malformedResponse("too large for a frame", Head, Payload);

  wire::Reader H(Head);
  uint8_t Status = H.enumValue(1, /*ZeroIsValid=*/true, "status");
  uint32_t NumDiags = H.listCount(5);
  for (uint32_t I = 0; I < NumDiags; ++I) {
    H.enumValue(static_cast<uint8_t>(Severity::Note), /*ZeroIsValid=*/true, "severity");
    H.string();
  }
  if (Error E = H.finish())
    malformedResponse("head: " + toString(std::move(E)), Head, Payload);

  wire::Reader P(Payload);
  if (Status == static_cast<uint8_t>(Status::Error)) {
    uint8_t Code = P.u8();
    if (!P.failed() && !isErrorCode(Code))
      P.fail("invalid error code");
    // coop's own failures would mean a bug: the stand-ins never ask for one.
    if (Code == static_cast<uint8_t>(ErrorCode::InternalError))
      P.fail("internal_error");
    P.string();
  } else {
    if (Body.empty())
      P.fail("an ok response to an empty request");
    else
      decodeResult(static_cast<uint8_t>(Body[0]), P);
  }
  if (Error E = P.finish())
    malformedResponse("payload: " + toString(std::move(E)), Head, Payload);
}

} // namespace

extern "C" int LLVMFuzzerInitialize(int *, char ***) {
  InitializeAllTargetInfos();
  InitializeAllTargets();
  InitializeAllTargetMCs();
  InitializeAllAsmPrinters();
  InitializeAllAsmParsers();
  return 0;
}

extern "C" int LLVMFuzzerTestOneInput(const uint8_t *Data, size_t Size) {
  // libFuzzer passes a heap block of exactly Size bytes, so ASan catches any read past its end.
  StringRef BodyRef(reinterpret_cast<const char *>(Data), Size);
  SmallVector<char, 0> Head;
  SmallVector<char, 0> Payload;
  std::vector<Diagnostic> Diags;
  respond(BodyRef, Head, Payload, Diags);
  checkResponse(BodyRef, StringRef(Head.data(), Head.size()),
                StringRef(Payload.data(), Payload.size()));
  return 0;
}
