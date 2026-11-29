#include "protocol.h"

#include "llvm/Support/Errc.h"
#include "llvm/Support/raw_ostream.h"

using namespace llvm;

namespace coop {

char RequestError::ID = 0;

void RequestError::log(raw_ostream &OS) const { OS << Message; }

std::error_code RequestError::convertToErrorCode() const {
  return make_error_code(errc::invalid_argument);
}

Error finishDecoding(wire::Reader &Request) {
  if (Error E = Request.finish())
    return requestError(ErrorCode::MalformedRequest,
                        "malformed request: " + toString(std::move(E)));
  return Error::success();
}

} // namespace coop
