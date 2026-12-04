// The modules and pipelines that a fuzzer build of coop accepts (see src/fuzzing.h): a few small
// modules that between them reach the paths of loading, linking, reconciliation with a target,
// optimization, and code generation, including their failures, and a few pipelines, valid and
// not.

#include "fuzzing.h"

#include "llvm/ADT/STLExtras.h"

using namespace llvm;

namespace coop::fuzzing {

namespace {

// Indexed by a module's single byte; fuzz/make-corpus.py knows these by number.
constexpr StringRef Modules[] = {
  // 0: no triple or data layout, so it goes with any target.
  R"(define i32 @f(i32 %x) {
  %y = add i32 %x, 1
  ret i32 %y
}
)",
  // 1: defines @f too, so linking it with 0 fails (unless only what's needed is linked).
  R"(define i32 @f(i32 %x) {
  ret i32 %x
}

define i32 @g(i32 %x) {
  %y = call i32 @f(i32 %x)
  ret i32 %y
}
)",
  // 2: uses @f, which 0 defines; something to inline, internalize, and drop.
  R"(declare i32 @f(i32)

define internal i32 @helper(i32 %x) {
  %y = mul i32 %x, 3
  ret i32 %y
}

define i32 @entry(i32 %x) {
  %a = call i32 @helper(i32 %x)
  %b = call i32 @f(i32 %a)
  ret i32 %b
}

define i32 @unused(i32 %x) {
  ret i32 %x
}
)",
  // 3: x86-64 ELF, PIC by its module flag, with a loop to unroll and vectorize.
  R"(target datalayout = "e-m:e-p270:32:32-p271:32:32-p272:64:64-i64:64-i128:128-f80:128-n8:16:32:64-S128"
target triple = "x86_64-unknown-linux-gnu"

define void @scale(ptr %p, i64 %n) {
entry:
  %empty = icmp eq i64 %n, 0
  br i1 %empty, label %done, label %loop

loop:
  %i = phi i64 [ 0, %entry ], [ %next, %loop ]
  %addr = getelementptr inbounds float, ptr %p, i64 %i
  %v = load float, ptr %addr
  %w = fmul float %v, 2.0
  store float %w, ptr %addr
  %next = add nuw i64 %i, 1
  %more = icmp ult i64 %next, %n
  br i1 %more, label %loop, label %done

done:
  ret void
}

!llvm.module.flags = !{!0}
!0 = !{i32 8, !"PIC Level", i32 2}
)",
  // 4: AArch64 Linux, with the large code model by its module flag.
  R"(target triple = "aarch64-unknown-linux-gnu"

define i64 @f(i64 %x) {
  %y = shl i64 %x, 2
  ret i64 %y
}

!llvm.module.flags = !{!0}
!0 = !{i32 1, !"Code Model", i32 4}
)",
  // 5: RISC-V with an ABI by its module flag.
  R"(target triple = "riscv64-unknown-linux-gnu"

define double @f(double %x) {
  %y = fadd double %x, 1.0
  ret double %y
}

!llvm.module.flags = !{!0}
!0 = !{i32 1, !"target-abi", !"lp64d"}
)",
  // 6: WebAssembly.
  R"(target triple = "wasm32-unknown-unknown"

define i32 @f(i32 %x) {
  %y = xor i32 %x, 7
  ret i32 %y
}
)",
  // 7: fails the verifier.
  R"(define i32 @f(i32 %x) {
  %y = add i32 %y, %x
  ret i32 %y
}
)",
  // 8: inline assembly that the integrated assembler rejects, so only assembly output works.
  R"(target triple = "x86_64-unknown-linux-gnu"

define void @f() {
  call void asm sideeffect "not_an_instruction", ""()
  ret void
}
)",
  // 9: a 32-bit data layout without a triple, which most targets don't match.
  R"(target datalayout = "e-m:e-p:32:32-i64:64-n32-S128"

define i32 @f(i32 %x) {
  ret i32 %x
}
)",
  // 10: an x86-64 triple with AArch64's data layout, which can't be reconciled.
  R"(target datalayout = "e-m:e-i8:8:32-i16:16:32-i64:64-i128:128-n32:64-S128-Fn32"
target triple = "x86_64-unknown-linux-gnu"

define i32 @f(i32 %x) {
  ret i32 %x
}
)",
  // 11: two identical functions, for merge-functions.
  R"(define linkonce_odr i32 @a(i32 %x) {
  %y = mul i32 %x, %x
  %z = add i32 %y, 5
  ret i32 %z
}

define linkonce_odr i32 @b(i32 %x) {
  %y = mul i32 %x, %x
  %z = add i32 %y, 5
  ret i32 %z
}

define i32 @c(i32 %x) {
  %p = call i32 @a(i32 %x)
  %q = call i32 @b(i32 %p)
  ret i32 %q
}
)",
  // 12: Mach-O on AArch64, with data.
  R"(target triple = "arm64-apple-macosx13.0.0"

@table = constant [4 x i32] [i32 1, i32 2, i32 3, i32 4]
@counter = global i32 0

define i32 @lookup(i64 %i) {
  %p = getelementptr inbounds [4 x i32], ptr @table, i64 0, i64 %i
  %v = load i32, ptr %p
  %c = load i32, ptr @counter
  %d = add i32 %c, 1
  store i32 %d, ptr @counter
  ret i32 %v
}
)",
  // 13: a triple that no target matches.
  R"(target triple = "nonsense-unknown-nowhere"

define void @f() {
  ret void
}
)",
};

constexpr StringRef Pipelines[] = {
  // Not default<Os> or default<Oz>: LLVM 23 reports a fatal error for those levels.
  "default<O0>", "default<O1>", "default<O2>", "default<O3>", "lto<O2>", "thinlto-pre-link<O2>",
  "instcombine", "function(sroa,instcombine)", "globaldce", "inline", "verify",
  // Invalid ones.
  "bogus", "default<O9>", "function(", "loop(instcombine)",
};

} // namespace

std::optional<StringRef> standInModule(StringRef Data) {
  if (Data.size() != 1)
    return std::nullopt;
  size_t Index = static_cast<unsigned char>(Data[0]);
  if (Index >= std::size(Modules))
    return std::nullopt;
  return Modules[Index];
}

bool isAllowedPipeline(StringRef Pipeline) { return is_contained(Pipelines, Pipeline); }

} // namespace coop::fuzzing
