// The -coop-bench mode; see bench.cpp.

#ifndef COOP_BENCH_H
#define COOP_BENCH_H

namespace coop {

/// Runs the benchmark \p Runs times on the module read from stdin; returns an exit status.
int runBenchmark(unsigned Runs);

} // namespace coop

#endif // COOP_BENCH_H
