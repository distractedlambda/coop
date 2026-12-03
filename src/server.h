// The request loop.

#ifndef COOP_SERVER_H
#define COOP_SERVER_H

#include "protocol.h"

#include "llvm/ADT/SmallVector.h"
#include "llvm/ADT/StringRef.h"

#include <vector>

namespace coop {

/// Carries out the request whose frame body is \p Body, and puts the response's body in \p Head
/// (status and diagnostics) and \p Payload (the rest), replacing their contents. \p Diags is
/// scratch space for the diagnostics. The response always fits in a frame.
void respond(llvm::StringRef Body, llvm::SmallVectorImpl<char> &Head,
             llvm::SmallVectorImpl<char> &Payload, std::vector<Diagnostic> &Diags);

/// Answers requests from \p InFd on \p OutFd until \p InFd reaches EOF; returns the process's exit
/// status.
int serve(int InFd, int OutFd);

} // namespace coop

#endif // COOP_SERVER_H
