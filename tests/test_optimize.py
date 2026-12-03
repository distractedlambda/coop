"""Tests of module loading and linking, and of the Optimize request."""

import re

from coop_client import (
    CoopError, Encoder, ErrorCode, OutputFormat, RequestKind, Severity, encode_modules,
    encode_optimize_options, encode_target_spec, optimize_body)
from harness import CoopTestCase

BITCODE_MAGIC = b"BC\xc0\xde"

X86_64_LINUX = "x86_64-unknown-linux-gnu"
X86_64_LINUX_LAYOUT = (
    "e-m:e-p270:32:32-p271:32:32-p272:64:64-i64:64-i128:128-f80:128-n8:16:32:64-S128")
AARCH64_LINUX = "aarch64-unknown-linux-gnu"

# A program in two modules: main calls helper, which the library defines along with a function
# that nothing uses.
MAIN = """
declare i32 @helper(i32)

define i32 @main(i32 %x) {
  %y = call i32 @helper(i32 %x)
  ret i32 %y
}
"""

LIBRARY = """
define i32 @helper(i32 %x) {
  %y = mul i32 %x, 3
  ret i32 %y
}

define i32 @unused(i32 %x) {
  ret i32 %x
}
"""

# Parses, but the verifier rejects it: %x doesn't dominate its use.
UNVERIFIABLE = """
define i32 @f(i1 %c) {
entry:
  br i1 %c, label %a, label %b
a:
  %x = add i32 1, 2
  br label %b
b:
  ret i32 %x
}
"""

# A loop that the loop vectorizer vectorizes for x86-64.
VECTORIZABLE = f"""
target triple = "{X86_64_LINUX}"

define void @add(ptr noalias %a, ptr noalias %b, ptr noalias %c, i64 %n) {{
entry:
  %empty = icmp eq i64 %n, 0
  br i1 %empty, label %exit, label %loop
loop:
  %i = phi i64 [ 0, %entry ], [ %next, %loop ]
  %pb = getelementptr inbounds i32, ptr %b, i64 %i
  %pc = getelementptr inbounds i32, ptr %c, i64 %i
  %vb = load i32, ptr %pb
  %vc = load i32, ptr %pc
  %sum = add i32 %vb, %vc
  %pa = getelementptr inbounds i32, ptr %a, i64 %i
  store i32 %sum, ptr %pa
  %next = add nuw i64 %i, 1
  %done = icmp eq i64 %next, %n
  br i1 %done, label %exit, label %loop
exit:
  ret void
}}
"""

# A function that the inliner inlines at the default threshold, but not at a threshold of 0.
CALLEE = (
    "define i32 @callee(i32 %a0, i32 %x) {\n"
    + "".join(f"  %m{i} = mul i32 %a{i}, {i + 3}\n  %a{i + 1} = xor i32 %m{i}, %x\n"
              for i in range(10))
    + """  ret i32 %a10
}

define i32 @caller(i32 %x) {
  %y = call i32 @callee(i32 %x, i32 %x)
  ret i32 %y
}
""")

# Two identical functions, which merge_functions merges.
TWINS = """
define i64 @f(i64 %x, i64 %y) {
  %a = mul i64 %x, %y
  %b = xor i64 %a, 12345
  %c = add i64 %b, %x
  %d = mul i64 %c, %y
  ret i64 %d
}

define i64 @g(i64 %x, i64 %y) {
  %a = mul i64 %x, %y
  %b = xor i64 %a, 12345
  %c = add i64 %b, %x
  %d = mul i64 %c, %y
  ret i64 %d
}
"""


def defined_functions(ir):
    """The names of the functions that textual IR defines."""
    return set(re.findall(r"^define [^@]*@([\w.]+)\(", ir, re.MULTILINE))


def with_triple(ir, triple):
    return f'target triple = "{triple}"\n' + ir


class LoadingTest(CoopTestCase):
    def test_text_round_trip(self):
        out = self.coop.optimize([LIBRARY]).result
        self.assertEqual(defined_functions(out), {"helper", "unused"})
        # coop's output is a fixed point.
        self.assertEqual(self.coop.optimize([out]).result, out)

    def test_bitcode_round_trip(self):
        bc = self.coop.optimize([LIBRARY], output_format=OutputFormat.BITCODE).result
        self.assertTrue(bc.startswith(BITCODE_MAGIC))
        text = self.coop.optimize([LIBRARY]).result
        self.assertEqual(self.coop.optimize([bc]).result, text)
        # Bitcode and text mix in one request.
        out = self.coop.optimize([MAIN, bc]).result
        self.assertEqual(defined_functions(out), {"main", "helper", "unused"})

    def test_no_triple_no_target(self):
        out = self.coop.optimize([LIBRARY]).result
        self.assertNotIn("target triple", out)
        self.assertNotIn("target datalayout", out)

    def test_module_triple_gets_layout(self):
        out = self.coop.optimize([with_triple(LIBRARY, X86_64_LINUX)]).result
        self.assertIn(f'target triple = "{X86_64_LINUX}"', out)
        self.assertIn(f'target datalayout = "{X86_64_LINUX_LAYOUT}"', out)

    def test_invalid_text(self):
        with self.assertRaises(CoopError) as cm:
            self.coop.optimize([MAIN, "define i32 @f() {\n  ret i64 0\n}\n"])
        self.assertEqual(cm.exception.code, ErrorCode.INVALID_MODULE)
        self.assertTrue(cm.exception.message.startswith("module 2:2:"), cm.exception.message)

    def test_invalid_bitcode(self):
        bc = self.coop.optimize([LIBRARY], output_format=OutputFormat.BITCODE).result
        for bad in (BITCODE_MAGIC + b"\xff" * 60, bc[:len(bc) // 2]):
            with self.assertRaises(CoopError) as cm:
                self.coop.optimize([bad])
            self.assertEqual(cm.exception.code, ErrorCode.INVALID_MODULE)
            self.assertTrue(cm.exception.message.startswith("module 1: "), cm.exception.message)

    def test_garbage(self):
        with self.assertRaises(CoopError) as cm:
            self.coop.optimize([b"\x00\x01\x02garbage"])
        self.assertEqual(cm.exception.code, ErrorCode.INVALID_MODULE)

    def test_empty_module(self):
        # Valid textual IR, with nothing in it.
        self.assertEqual(defined_functions(self.coop.optimize([b"", MAIN]).result), {"main"})

    def test_verification_failure(self):
        with self.assertRaises(CoopError) as cm:
            self.coop.optimize([MAIN, UNVERIFIABLE])
        self.assertEqual(cm.exception.code, ErrorCode.VERIFICATION_FAILURE)
        self.assertIn("module 2", cm.exception.message)
        self.assertIn("does not dominate", cm.exception.message)


class LinkingTest(CoopTestCase):
    def test_link(self):
        out = self.coop.optimize([MAIN, LIBRARY]).result
        self.assertEqual(defined_functions(out), {"main", "helper", "unused"})

    def test_link_only_needed(self):
        out = self.coop.optimize([MAIN, LIBRARY], link_only_needed=True).result
        self.assertEqual(defined_functions(out), {"main", "helper"})

    def test_symbol_conflict(self):
        with self.assertRaises(CoopError) as cm:
            self.coop.optimize([LIBRARY, MAIN, LIBRARY])
        self.assertEqual(cm.exception.code, ErrorCode.LINK_FAILURE)
        self.assertIn("module 3", cm.exception.message)
        self.assertIn("multiply defined", cm.exception.message)
        self.assertTrue(any(d.severity == Severity.ERROR for d in cm.exception.diagnostics))

    def test_different_triples_warn(self):
        response = self.coop.optimize(
            [with_triple(MAIN, X86_64_LINUX), with_triple(LIBRARY, AARCH64_LINUX)])
        self.assertIn(f'target triple = "{X86_64_LINUX}"', response.result)
        warnings = [d for d in response.diagnostics if d.severity == Severity.WARNING]
        self.assertTrue(any("different target triples" in d.message for d in warnings),
                        response.diagnostics)


class TargetTest(CoopTestCase):
    def test_spec_gives_triple_and_layout(self):
        out = self.coop.optimize([LIBRARY], target={"triple": "x86_64-linux-gnu"}).result
        self.assertIn(f'target triple = "{X86_64_LINUX}"', out)
        self.assertIn(f'target datalayout = "{X86_64_LINUX_LAYOUT}"', out)

    def test_spec_without_triple_uses_module_triple(self):
        out = self.coop.optimize(
            [with_triple(LIBRARY, X86_64_LINUX)], target={"cpu": "skylake"}).result
        self.assertIn(f'target triple = "{X86_64_LINUX}"', out)

    def test_no_triple_anywhere(self):
        with self.assertRaises(CoopError) as cm:
            self.coop.optimize([LIBRARY], target={"cpu": "skylake"})
        self.assertEqual(cm.exception.code, ErrorCode.INVALID_TARGET_SPEC)

    def test_triple_mismatch(self):
        with self.assertRaises(CoopError) as cm:
            self.coop.optimize(
                [with_triple(LIBRARY, X86_64_LINUX)], target={"triple": AARCH64_LINUX})
        self.assertEqual(cm.exception.code, ErrorCode.TARGET_MISMATCH)
        # The same triple, spelled differently, is fine.
        self.coop.optimize([with_triple(LIBRARY, X86_64_LINUX)],
                           target={"triple": "x86_64-linux-gnu"})

    def test_layout_mismatch(self):
        ir = f'target datalayout = "E-p:32:32"\n' + LIBRARY
        with self.assertRaises(CoopError) as cm:
            self.coop.optimize([ir], target={"triple": X86_64_LINUX})
        self.assertEqual(cm.exception.code, ErrorCode.TARGET_MISMATCH)
        self.assertIn("data layout", cm.exception.message)
        # Without a target spec, the module's triple picks the target all the same.
        with self.assertRaises(CoopError) as cm:
            self.coop.optimize([with_triple(ir, X86_64_LINUX)])
        self.assertEqual(cm.exception.code, ErrorCode.TARGET_MISMATCH)
        # Without a triple, there's nothing to check it against.
        self.coop.optimize([ir])

    def test_unknown_module_triple(self):
        with self.assertRaises(CoopError) as cm:
            self.coop.optimize([with_triple(LIBRARY, "nonesuch-unknown-unknown")])
        self.assertEqual(cm.exception.code, ErrorCode.UNKNOWN_TARGET)

    def test_invalid_cpu(self):
        with self.assertRaises(CoopError) as cm:
            self.coop.optimize([LIBRARY], target={"triple": X86_64_LINUX, "cpu": "cortex-a53"})
        self.assertEqual(cm.exception.code, ErrorCode.INVALID_TARGET_SPEC)


class PipelineTest(CoopTestCase):
    def test_inlining_and_internalize(self):
        out = self.coop.optimize(
            [MAIN, LIBRARY], pipeline="default<O2>", preserve=["main"]).result
        self.assertEqual(defined_functions(out), {"main"})
        self.assertIn("mul i32 %x, 3", out)
        self.assertNotIn("call", out)

    def test_without_preserve_nothing_is_deleted(self):
        out = self.coop.optimize([MAIN, LIBRARY], pipeline="default<O2>").result
        self.assertEqual(defined_functions(out), {"main", "helper", "unused"})
        # main still inlines helper.
        self.assertNotIn("call", out.split("@main")[1].split("}")[0])

    def test_preserve_without_pipeline(self):
        out = self.coop.optimize([MAIN, LIBRARY], preserve=["main"]).result
        self.assertIn("define internal i32 @helper", out)
        self.assertIn("define internal i32 @unused", out)
        self.assertIn("define i32 @main", out)

    def test_preserve_undefined_warns(self):
        response = self.coop.optimize([MAIN, LIBRARY], preserve=["main", "nonesuch", "main"])
        warnings = [d.message for d in response.diagnostics if d.severity == Severity.WARNING]
        self.assertEqual(len(warnings), 1, response.diagnostics)
        self.assertIn("nonesuch", warnings[0])

    def test_explicit_pipeline(self):
        out = self.coop.optimize([MAIN, LIBRARY], pipeline="globaldce", preserve=["main"]).result
        self.assertEqual(defined_functions(out), {"main", "helper"})
        self.assertIn("call i32 @helper", out)

    def test_invalid_pipeline(self):
        for pipeline in ("no-such-pass", "default<O7>", "function(", "instcombine<nonesuch>"):
            with self.assertRaises(CoopError) as cm:
                self.coop.optimize([LIBRARY], pipeline=pipeline)
            self.assertEqual(cm.exception.code, ErrorCode.INVALID_PIPELINE, pipeline)

    def test_size_levels(self):
        # LLVM 23 reports these as fatal errors; coop rejects them first (found by fuzzing).
        for pipeline in ("default<Os>", "default<Oz>", "lto<Oz>", "thinlto-pre-link<Os>",
                         "function(loop-unroll<Oz>)", "function(loop-unroll<full-unroll-max=8;Os>)",
                         "function-simplification<Oz>", "globaldce,default<Oz>"):
            with self.assertRaises(CoopError) as cm:
                self.coop.optimize([LIBRARY], pipeline=pipeline)
            self.assertEqual(cm.exception.code, ErrorCode.INVALID_PIPELINE, pipeline)
            self.assertIn("optimization level O", cm.exception.message)
        # The process survived all of them.
        self.coop.optimize([LIBRARY], pipeline="default<O2>")

    def test_loop_vectorization(self):
        # On at O2 and O3, off at O1, whatever the tuning options say.
        for level, vectorized in (("O1", False), ("O2", True), ("O3", True)):
            out = self.coop.optimize([VECTORIZABLE], pipeline=f"default<{level}>").result
            self.assertEqual(bool(re.search(r"<\d+ x i32>", out)), vectorized, level)
        # LLVM's command-line option turns it off for a process.
        coop = self.start("-vectorize-loops=false")
        out = coop.optimize([VECTORIZABLE], pipeline="default<O3>").result
        self.assertNotRegex(out, r"<\d+ x i32>")

    def test_loop_interleaving(self):
        out = self.coop.optimize([VECTORIZABLE], pipeline="default<O3>").result
        self.assertEqual(out.count("add <4 x i32>"), 2)
        out = self.coop.optimize(
            [VECTORIZABLE], pipeline="default<O3>", loop_interleaving=False).result
        self.assertEqual(out.count("add <4 x i32>"), 1)

    def test_inliner_threshold(self):
        for threshold, inlined in ((None, True), (-1, True), (0, False), (1000, True),
                                   (1_000_000, True)):
            out = self.coop.optimize(
                [CALLEE], pipeline="default<O2>", inliner_threshold=threshold).result
            self.assertEqual("call i32 @callee" not in out, inlined, threshold)

    def test_merge_functions(self):
        out = self.coop.optimize([TWINS], pipeline="default<O2>").result
        self.assertEqual(out.count("xor i64"), 2)
        out = self.coop.optimize([TWINS], pipeline="default<O2>", merge_functions=True).result
        self.assertEqual(out.count("xor i64"), 1)

    def test_all_tuning_options(self):
        # Every option present, in both directions, still gives a valid module.
        for flag in (False, True):
            self.coop.optimize(
                [VECTORIZABLE], pipeline="default<O2>", loop_interleaving=flag,
                loop_unrolling=flag, merge_functions=flag, inliner_threshold=-1 if flag else 0)

    def test_remarks(self):
        coop = self.start("-pass-remarks=inline")
        response = coop.optimize([MAIN, LIBRARY], pipeline="default<O2>")
        remarks = [d.message for d in response.diagnostics if d.severity == Severity.REMARK]
        self.assertTrue(any("inlined into" in r for r in remarks), response.diagnostics)
        # Without the option, there are none.
        response = self.coop.optimize([MAIN, LIBRARY], pipeline="default<O2>")
        self.assertEqual(response.diagnostics, [])

    def test_many_requests(self):
        for _ in range(50):
            out = self.coop.optimize(
                [MAIN, LIBRARY], pipeline="default<O2>", preserve=["main"],
                output_format=OutputFormat.BITCODE).result
            self.assertTrue(out.startswith(BITCODE_MAGIC))


class DecodingTest(CoopTestCase):
    def assert_malformed(self, body, fragment=None):
        with self.assertRaises(CoopError) as cm:
            self.coop.request(body, None)
        self.assertEqual(cm.exception.code, ErrorCode.MALFORMED_REQUEST)
        if fragment:
            self.assertIn(fragment, cm.exception.message)

    def test_valid_body(self):
        # The pieces below build valid requests unless changed.
        self.coop.request(optimize_body([LIBRARY]), lambda d: d.bytes())

    def test_no_modules(self):
        self.assert_malformed(optimize_body([]), "at least one module")

    def test_invalid_bool(self):
        body = bytearray(optimize_body([LIBRARY]))
        # The link_only_needed bool follows the one module.
        offset = 1 + 4 + 4 + len(LIBRARY)
        self.assertEqual(body[offset], 0)
        body[offset] = 2
        self.assert_malformed(bytes(body), "invalid bool 2")

    def test_invalid_output_format(self):
        body = bytearray(optimize_body([LIBRARY]))
        body[-1] = 2
        self.assert_malformed(bytes(body), "invalid output format 2")

    def test_invalid_option_bool(self):
        e = encode_modules(Encoder().u8(RequestKind.OPTIMIZE), [LIBRARY])
        e.u8(0)  # no target
        e.string("").u8(0)  # pipeline, no preserve
        e.u8(1).u8(7)  # loop_interleaving: present, but not a bool
        e.raw(bytes(3))
        self.assert_malformed(e.build(), "invalid bool 7")

    def test_invalid_inliner_threshold(self):
        # LLVM asserts that thresholds aren't negative (-1 means the default), and its arithmetic
        # overflows for large ones.
        for threshold in (-2, -100, -2**31, 1_000_001, 2**31 - 1):
            self.assert_malformed(
                optimize_body([LIBRARY], inliner_threshold=threshold),
                f"invalid inliner threshold {threshold}")

    def test_invalid_option_tag(self):
        e = encode_modules(Encoder().u8(RequestKind.OPTIMIZE), [LIBRARY])
        e.u8(3)
        self.assert_malformed(e.build(), "invalid option tag 3")

    def test_truncated(self):
        body = optimize_body(
            [MAIN, LIBRARY], target={"triple": X86_64_LINUX}, pipeline="default<O2>",
            preserve=["main"], inliner_threshold=100)
        for length in range(1, len(body)):
            self.assert_malformed(body[:length])

    def test_bytes_left_over(self):
        self.assert_malformed(optimize_body([LIBRARY]) + b"\x00", "1 bytes left over")
