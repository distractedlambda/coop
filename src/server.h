// The request loop.

#ifndef COOP_SERVER_H
#define COOP_SERVER_H

namespace coop {

/// Answers requests from \p InFd on \p OutFd until \p InFd reaches EOF; returns the process's exit
/// status.
int serve(int InFd, int OutFd);

} // namespace coop

#endif // COOP_SERVER_H
