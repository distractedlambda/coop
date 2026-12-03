// LLVM's command-line options that LLVM itself changes while handling a request. coop restores
// them before each request, so that no request's result depends on the requests before it.

#ifndef COOP_OPTIONS_H
#define COOP_OPTIONS_H

namespace coop {

/// Records the values that coop's command line (\p Argv, which LLVM has parsed already) gives the
/// options that LLVM changes while handling requests.
void recordMutableOptions(int Argc, const char *const *Argv);

/// Gives the options that LLVM changes while handling requests the values from coop's command
/// line (those recordMutableOptions recorded), or their defaults.
void restoreMutableOptions();

} // namespace coop

#endif // COOP_OPTIONS_H
