"""Tests of the target queries, ListTargets and DescribeTarget, and of target specs."""

import struct

from coop_client import (
    CoopError, Encoder, ErrorCode, ObjectFormat, RequestKind, decode_target_description,
    encode_target_spec)
from harness import CoopTestCase

# A module to compile for RISC-V target specs.
RISCV_MODULE = """
define i32 @arith(i32 %x, i32 %y) {
  %a = mul i32 %x, %y
  ret i32 %a
}
"""

# Targets that every build should have (all of them are in LLVM's "all").
EXPECTED_TARGETS = {
    "aarch64", "amdgpu", "arm", "avr", "bpfel", "hexagon", "loongarch64", "mips64", "msp430",
    "nvptx64", "ppc64", "ppc64le", "riscv32", "riscv64", "sparcv9", "spirv64", "systemz", "thumb",
    "ve", "wasm32", "wasm64", "x86", "x86-64", "xcore"}

# Architectures of the targets above and more; each should resolve and get a target machine.
ARCHES = [
    "aarch64", "aarch64_be", "arm64_32", "amdgcn", "r600", "arm", "armeb", "thumb", "thumbeb",
    "avr", "bpfel", "bpfeb", "hexagon", "lanai", "loongarch32", "loongarch64", "mips", "mipsel",
    "mips64", "mips64el", "msp430", "nvptx", "nvptx64", "powerpc", "powerpcle", "powerpc64",
    "powerpc64le", "riscv32", "riscv64", "sparc", "sparcv9", "sparcel", "s390x", "spirv",
    "spirv32", "spirv64", "ve", "wasm32", "wasm64", "i386", "x86_64", "xcore"]

# (triple as sent, normalized triple, target, object format, pointer size, little endian, data
# layout), as LLVM 23 has them.
LAYOUTS = [
    ("x86_64-linux-gnu", "x86_64-unknown-linux-gnu", "x86-64", ObjectFormat.ELF, 64, True,
     "e-m:e-p270:32:32-p271:32:32-p272:64:64-i64:64-i128:128-f80:128-n8:16:32:64-S128"),
    ("x86_64-windows-gnu", "x86_64-unknown-windows-gnu", "x86-64", ObjectFormat.COFF, 64, True,
     "e-m:w-p270:32:32-p271:32:32-p272:64:64-i64:64-i128:128-f80:128-n8:16:32:64-S128"),
    ("x86_64-apple-darwin", "x86_64-apple-darwin", "x86-64", ObjectFormat.MACHO, 64, True,
     "e-m:o-p270:32:32-p271:32:32-p272:64:64-i64:64-i128:128-f80:128-n8:16:32:64-S128"),
    ("i686-pc-windows-msvc", "i686-pc-windows-msvc", "x86", ObjectFormat.COFF, 32, True,
     "e-m:x-p:32:32-p270:32:32-p271:32:32-p272:64:64-i64:64-i128:128-f80:128-n8:16:32-a:0:32-S32"),
    ("aarch64-linux-gnu", "aarch64-unknown-linux-gnu", "aarch64", ObjectFormat.ELF, 64, True,
     "e-m:e-p270:32:32-p271:32:32-p272:64:64-i8:8:32-i16:16:32-i64:64-i128:128-n32:64-S128-Fn32"),
    ("aarch64-apple-macosx14.0.0", "aarch64-apple-macosx14.0.0", "aarch64", ObjectFormat.MACHO,
     64, True, "e-m:o-p270:32:32-p271:32:32-p272:64:64-i64:64-i128:128-n32:64-S128-Fn32"),
    ("riscv64-linux-gnu", "riscv64-unknown-linux-gnu", "riscv64", ObjectFormat.ELF, 64, True,
     "e-m:e-p:64:64-i64:64-i128:128-n32:64-S128"),
    ("wasm32-unknown-unknown", "wasm32-unknown-unknown", "wasm32", ObjectFormat.WASM, 32, True,
     "e-m:e-p:32:32-p10:8:8-p20:8:8-i64:64-i128:128-n32:64-S128-ni:1:10:20"),
    ("powerpc64-ibm-aix", "powerpc64-ibm-aix", "ppc64", ObjectFormat.XCOFF, 64, False,
     "E-m:a-Fi64-i64:64-i128:128-n32:64-f64:32:64-S128-v256:256:256-v512:512:512"),
    ("s390x-ibm-zos", "s390x-ibm-zos", "systemz", ObjectFormat.GOFF, 64, False,
     "E-S64-m:l-p1:32:32-i1:8:16-i8:8:16-i64:64-f128:64-v128:64-a:8:16-n32:64"),
    ("spirv64-unknown-unknown", "spirv64-unknown-unknown", "spirv64", ObjectFormat.SPIRV, 64,
     True, "e-i64:64-v16:16-v24:32-v32:32-v48:64-v96:128-v192:256-v256:256-v512:512-v1024:1024"
     "-n8:16:32:64-G1"),
    ("nvptx64-nvidia-cuda", "nvptx64-nvidia-cuda", "nvptx64", ObjectFormat.ELF, 64, True,
     "e-p6:32:32-i64:64-i128:128-i256:256-v16:16-v32:32-n16:32:64"),
]


def describe_body(triple=None, cpu="", features=""):
    return encode_target_spec(
        Encoder().u8(RequestKind.DESCRIBE_TARGET), triple, cpu, features).build()


class ListTargetsTest(CoopTestCase):
    def test_contents(self):
        targets = self.coop.list_targets()
        names = [t["name"] for t in targets]
        self.assertEqual(names, sorted(names))
        self.assertEqual(len(names), len(set(names)))
        self.assertLessEqual(EXPECTED_TARGETS, set(names))
        for t in targets:
            self.assertNotEqual(t["description"], "", t["name"])
            self.assertTrue(t["has_target_machine"], t["name"])
        by_name = {t["name"]: t for t in targets}
        self.assertIn("X86", by_name["x86-64"]["description"])

    def test_bytes_left_over(self):
        with self.assertRaises(CoopError) as cm:
            self.coop.request(bytes([RequestKind.LIST_TARGETS, 0]), None)
        self.assertEqual(cm.exception.code, ErrorCode.MALFORMED_REQUEST)
        self.assertIn("1 bytes left over", cm.exception.message)


class DescribeTargetTest(CoopTestCase):
    def assertError(self, code, pattern, **spec):
        with self.assertRaises(CoopError) as cm:
            self.coop.describe_target(**spec)
        self.assertEqual(cm.exception.code, code)
        self.assertRegex(cm.exception.message, pattern)
        self.assertEqual(cm.exception.diagnostics, [])

    def test_default_triple(self):
        info = self.coop.info()
        d = self.coop.describe_target()
        self.assertEqual(d["triple"], info["default_target_triple"])
        self.assertEqual(d, self.coop.describe_target(info["default_target_triple"]))

    def test_layouts(self):
        for triple, normalized, target, fmt, pointer_size, little, layout in LAYOUTS:
            with self.subTest(triple=triple):
                d = self.coop.describe_target(triple)
                self.assertEqual(d["triple"], normalized)
                self.assertEqual(d["target_name"], target)
                self.assertEqual(d["object_format"], fmt)
                self.assertEqual(d["pointer_size"], pointer_size)
                self.assertEqual(d["little_endian"], little)
                self.assertEqual(d["data_layout"], layout)

    def test_every_arch(self):
        names = {t["name"] for t in self.coop.list_targets()}
        reached = set()
        for arch in ARCHES:
            with self.subTest(arch=arch):
                d = self.coop.describe_target(arch)
                self.assertEqual(d["triple"], arch)
                self.assertIn(d["target_name"], names)
                self.assertNotEqual(d["data_layout"], "")
                self.assertEqual(d["data_layout"].startswith("E"), not d["little_endian"])
                reached.add(d["target_name"])
        self.assertLessEqual(EXPECTED_TARGETS, reached)
        self.assertEqual(self.coop.describe_target("avr")["pointer_size"], 16)

    def test_lists(self):
        d = self.coop.describe_target("x86_64-unknown-linux-gnu")
        self.assertEqual(d["cpu"], "generic")
        cpus = d["cpus"]
        self.assertEqual(cpus, sorted(cpus))
        self.assertLessEqual({"generic", "haswell", "znver4", "x86-64-v3"}, set(cpus))
        names = [f["name"] for f in d["features"]]
        self.assertEqual(names, sorted(names))
        self.assertLessEqual({"avx2", "avx512f", "sse4.2", "64bit-mode"}, set(names))
        by_name = {f["name"]: f["description"] for f in d["features"]}
        self.assertIn("AVX2", by_name["avx2"])
        self.assertEqual(d["enabled_features"], sorted(d["enabled_features"]))
        self.assertLessEqual(set(d["enabled_features"]), set(names))
        self.assertIn("64bit-mode", d["enabled_features"])
        self.assertNotIn("avx", d["enabled_features"])

        a = self.coop.describe_target("aarch64-unknown-linux-gnu")
        self.assertLessEqual({"generic", "neoverse-v2", "apple-a14", "cortex-a76"}, set(a["cpus"]))
        self.assertIn("sve2", [f["name"] for f in a["features"]])
        # An alias, which the list leaves out.
        self.assertNotIn("apple-m1", a["cpus"])

    def test_cpu(self):
        d = self.coop.describe_target("x86_64-linux-gnu", cpu="haswell")
        self.assertEqual(d["cpu"], "haswell")
        self.assertLessEqual({"avx", "avx2", "fma", "bmi2"}, set(d["enabled_features"]))
        self.assertNotIn("avx512f", d["enabled_features"])
        # The CPU doesn't change the data layout.
        self.assertEqual(d["data_layout"],
                         self.coop.describe_target("x86_64-linux-gnu")["data_layout"])
        # AArch64 accepts aliases and reports the CPU they stand for.
        a = self.coop.describe_target("aarch64-linux-gnu", cpu="apple-m1")
        self.assertEqual(a["cpu"], "apple-a14")
        n = self.coop.describe_target("nvptx64-nvidia-cuda", cpu="sm_90")
        self.assertEqual(n["cpu"], "sm_90")
        self.assertIn("sm_90", n["enabled_features"])

    def test_features(self):
        def enabled(cpu, features):
            return set(self.coop.describe_target(
                "x86_64-linux-gnu", cpu=cpu, features=features)["enabled_features"])

        self.assertNotIn("avx2", enabled("haswell", "-avx2"))
        self.assertIn("avx", enabled("haswell", "-avx2"))
        # Enabling a feature enables the features it implies.
        self.assertLessEqual({"avx512f", "avx2", "avx", "sse4.2"}, enabled("", "+avx512f"))
        # Disabling one disables the features that imply it.
        self.assertNotIn("avx2", enabled("haswell", "-avx"))
        # Later items win, and empty items are ignored.
        self.assertNotIn("avx2", enabled("", "+avx2,-avx2"))
        self.assertIn("avx2", enabled("", "-avx2,+avx2"))
        self.assertIn("avx2", enabled("", ",+avx2,,"))

    def test_native(self):
        info = self.coop.info()
        default = self.coop.describe_target()
        if default["triple"].split("-")[0] != info["process_triple"].split("-")[0]:
            self.skipTest("the default target triple isn't for the host's architecture")
        d = self.coop.describe_target(cpu="native")
        # Not necessarily the host CPU's name itself, which can be an alias (e.g., Apple's
        # "apple-m1" for "apple-a14").
        self.assertEqual(d["cpu"], self.coop.describe_target(cpu=info["host_cpu"])["cpu"])
        known = {f["name"] for f in d["features"]}
        enabled = set(d["enabled_features"])
        for feature in info["host_features"]:
            if feature.startswith("+") and feature[1:] in known:
                self.assertIn(feature[1:], enabled)

        # The spec's features come after the host's.
        on = [f[1:] for f in info["host_features"] if f.startswith("+") and f[1:] in known]
        if on:
            d = self.coop.describe_target(cpu="native", features="-" + on[0])
            self.assertNotIn(on[0], d["enabled_features"])

    def test_native_needs_the_host_arch(self):
        host_arch = self.coop.info()["process_triple"].split("-")[0]
        # Apple's triples spell AArch64 "arm64", which LLVM treats as the same architecture.
        host_arch = {"arm64": "aarch64"}.get(host_arch, host_arch)
        for triple in ("x86_64-linux-gnu", "aarch64-linux-gnu", "riscv64-linux-gnu",
                       "wasm32-unknown-unknown"):
            if triple.split("-")[0] == host_arch:
                continue
            with self.subTest(triple=triple):
                self.assertError(ErrorCode.INVALID_TARGET_SPEC, "native.*host's architecture",
                                 triple=triple, cpu="native")

    def test_unknown_target(self):
        self.assertError(ErrorCode.UNKNOWN_TARGET, "foo-bar-baz", triple="foo-bar-baz")
        self.assertError(ErrorCode.UNKNOWN_TARGET, '"unknown"', triple="")
        self.assertError(ErrorCode.UNKNOWN_TARGET, "x86-64", triple="x86-64")  # a target's name

    def test_invalid_spec(self):
        self.assertError(ErrorCode.INVALID_TARGET_SPEC, "'bogus' isn't a CPU of target x86-64",
                         triple="x86_64-linux-gnu", cpu="bogus")
        # A CPU of a different target.
        self.assertError(ErrorCode.INVALID_TARGET_SPEC, "'haswell' isn't a CPU",
                         triple="aarch64-linux-gnu", cpu="haswell")
        # LLVM prints help for these, rather than rejecting them.
        self.assertError(ErrorCode.INVALID_TARGET_SPEC, "isn't a CPU",
                         triple="x86_64-linux-gnu", cpu="help")
        self.assertError(ErrorCode.INVALID_TARGET_SPEC, "has no feature 'help'",
                         triple="x86_64-linux-gnu", features="+help")
        self.assertError(ErrorCode.INVALID_TARGET_SPEC, "has no feature 'bogus'",
                         triple="x86_64-linux-gnu", features="+avx2,+bogus")
        self.assertError(ErrorCode.INVALID_TARGET_SPEC, "has no feature 'sve'",
                         triple="x86_64-linux-gnu", features="+sve")
        self.assertError(ErrorCode.INVALID_TARGET_SPEC, "has no feature ''",
                         triple="x86_64-linux-gnu", features="+")
        self.assertError(ErrorCode.INVALID_TARGET_SPEC, "'avx2' doesn't start with",
                         triple="x86_64-linux-gnu", features="avx2")
        self.assertError(ErrorCode.INVALID_TARGET_SPEC, "' \\+avx2' doesn't start with",
                         triple="x86_64-linux-gnu", features="+sse4.2, +avx2")
        # Nothing reached LLVM, which would have printed warnings.
        self.coop.close()
        self.assertEqual(self.coop.stderr(), "")

    def test_amdgpu_subarchs(self):
        # LLVM parses any architecture starting with "amdgpu" as AMDGPU, and its TargetMachine
        # reports a fatal usage error for a subarchitecture it doesn't know, or a CPU of another
        # one, which coop leaves to LLVM.
        self.assertEqual(self.coop.describe_target("amdgpu9-amd-amdhsa", cpu="gfx900")["cpu"],
                         "gfx900")
        self.coop.describe_target("amdgcn-amd-amdhsa", cpu="gfx1100")
        self.coop.describe_target("amdgpu-amd-amdhsa")
        self.assertKnownCrash(lambda coop: coop.describe_target("amdgpu12.7-amd-amdhsa"),
                              "unknown subarch amdgpu12.7")
        self.assertKnownCrash(
            lambda coop: coop.describe_target("amdgpu9-amd-amdhsa", cpu="gfx1100"),
            "invalid cpu 'gfx1100' for subarch amdgpu9")

    def test_unsupported_triples(self):
        # LLVM accepts these, then asserts, crashes, quietly compiles something else, or (for
        # some of the ones coop rejects anyway, like the first and the fifth) reports a fatal
        # error.
        for triple in ("armv7-unknown-linux-gnueabi-coff", "spirv64v1.3-unknown-elf",
                       "x86_64-unknown-linux-gnu-macho", "aarch64_be-unknown-linux-gnu-macho",
                       "riscv64-unknown-linux-gnu-xcoff", "thumbv7-pc-windows-msvc-elf",
                       "thumbeb-apple-ios", "armeb-apple-macosx", "powerpc-apple-macosx",
                       "powerpc64le-apple-macosx"):
            with self.subTest(triple=triple):
                self.assertError(ErrorCode.UNSUPPORTED, "can't target", triple=triple)
        # The default object format, named or not, and a few others that work.
        for triple, fmt in (("riscv32-unknown-elf", ObjectFormat.ELF),
                            ("x86_64-unknown-linux-gnu-elf", ObjectFormat.ELF),
                            ("x86_64-pc-windows-msvc-coff", ObjectFormat.COFF),
                            ("x86_64-pc-windows-elf", ObjectFormat.ELF),
                            ("aarch64-apple-macosx-elf", ObjectFormat.ELF),
                            ("thumbv7em-apple-unknown-macho", ObjectFormat.MACHO),
                            ("arm64-unknown-unknown-macho", ObjectFormat.MACHO),
                            ("powerpc64-ibm-aix", ObjectFormat.XCOFF),
                            ("thumbv7-pc-windows-msvc", ObjectFormat.COFF),
                            # Only code generation fails for this (see test_compile.py).
                            ("armv7-pc-windows-msvc", ObjectFormat.COFF)):
            with self.subTest(triple=triple):
                self.assertEqual(self.coop.describe_target(triple)["object_format"], fmt)

    def test_riscv_isas(self):
        # RISC-V's subtarget reports a fatal usage error for a CPU and features that don't make a
        # valid ISA for the triple, which coop leaves to LLVM. DescribeTarget makes no subtarget,
        # so it answers.
        rv32, rv64 = "riscv32-unknown-elf", "riscv64-unknown-linux-gnu"
        for triple, cpu, features, message in (
                (rv64, "sifive-e31", "", "RV64 target requires an RV64 CPU"),
                (rv64, "", "-64bit", "RV64 target requires an RV64 CPU"),
                (rv32, "sifive-u74", "", "RV32 target requires an RV32 CPU"),
                (rv64, "rocket", "", "RV64 target requires an RV64 CPU"),
                (rv32, "rocket", "", "RV32 target requires an RV32 CPU"),
                (rv32, "", "+64bit", "RV32 and RV64 can't be combined"),
                (rv64, "", "+zcf", "'zcf' is only supported for 'rv32'"),
                (rv64, "", "+m,+xqci,+d", "'xqci' is only supported for 'rv32'")):
            with self.subTest(triple=triple, cpu=cpu, features=features):
                self.coop.describe_target(triple, cpu=cpu, features=features)
                spec = {"triple": triple, "cpu": cpu, "features": features}
                self.assertKnownCrash(
                    lambda coop: coop.compile([RISCV_MODULE], target=spec), message)
        for triple, cpu, features in ((rv32, "sifive-e31", "+xqci"), (rv64, "sifive-u74", ""),
                                      (rv64, "generic-rv64", "+zcb"), (rv32, "", "+zcf")):
            self.coop.compile([RISCV_MODULE],
                              target={"triple": triple, "cpu": cpu, "features": features})

    def test_arm_architectures(self):
        # LLVM parses any architecture starting with "arm" or "thumb" as ARM or Thumb, and its
        # code generator quietly compiles the ones it doesn't know for a subtarget without a CPU
        # or any features.
        for triple in ("arm-unknown-linux-gnueabi", "armeb-unknown-linux-gnueabi",
                       "thumbeb-none-eabi", "xscale-unknown-linux", "armv7s-apple-ios",
                       "thumbv8.1m.main-none-eabi"):
            self.coop.describe_target(triple)
        for arch in ("armv1x86_64", "armq"):
            self.assertError(ErrorCode.INVALID_TARGET_SPEC, f"'{arch}' isn't an ARM architecture",
                             triple=f"{arch}-unknown-linux-gnueabi")


class DescribeTargetDecodingTest(CoopTestCase):
    def assertMalformed(self, body, pattern):
        with self.assertRaises(CoopError) as cm:
            self.coop.request(body, decode_target_description)
        self.assertEqual(cm.exception.code, ErrorCode.MALFORMED_REQUEST)
        self.assertRegex(cm.exception.message, pattern)
        self.coop.info()

    def test_valid(self):
        for body in (describe_body(), describe_body("riscv64", "", "+m")):
            self.coop.request(body, decode_target_description)

    def test_truncated(self):
        body = describe_body("riscv64", "generic-rv64", "+m,+a")
        for n in range(1, len(body)):
            with self.subTest(length=n):
                self.assertMalformed(body[:n], "needs .* bytes")

    def test_bytes_left_over(self):
        self.assertMalformed(describe_body() + b"\x00", "1 bytes left over")
        self.assertMalformed(describe_body("x86_64") + b"xyz", "3 bytes left over")

    def test_invalid_option_tag(self):
        for tag in (2, 255):
            body = bytes([RequestKind.DESCRIBE_TARGET, tag]) + bytes(8)
            self.assertMalformed(body, rf"at offset 1: invalid option tag {tag}")

    def test_oversized_string(self):
        body = (bytes([RequestKind.DESCRIBE_TARGET, 1]) + struct.pack("<I", 1000) + b"x86_64"
                + bytes(8))
        self.assertMalformed(body, "at offset 6: the contents of bytes needs 1000 bytes")
