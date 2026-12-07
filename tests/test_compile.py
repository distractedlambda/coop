"""Tests of the Compile request."""

import signal
import struct

from coop_client import (
    EXIT_FATAL_ERROR, CodeModel, CoopCrash, CoopError, Decoder, Encoder, ErrorCode, OptLevel,
    OutputFormat, OutputKind, RelocModel, RequestKind, Severity, compile_body, encode_modules,
    encode_target_spec)
from harness import CoopTestCase
from test_targets import ARCHES

X86_64 = {"triple": "x86_64-unknown-linux-gnu"}
ASM = OutputKind.ASSEMBLY

# A function with something to compile, and a dso_local global whose address shows the relocation
# and code models at work.
ARITH = """
define i32 @arith(i32 %x, i32 %y) {
  %a = mul i32 %x, %y
  %b = add i32 %a, 7
  ret i32 %b
}
"""

# A function with a prologue (it saves the link register to make a call).
PROLOGUE = """
declare i32 @ext(i32)

define i32 @caller(i32 %x) {
  %y = call i32 @ext(i32 %x)
  %z = add i32 %y, 1
  ret i32 %z
}
"""

ADDRESS = """
@h = dso_local global i32 0

define ptr @address() {
  ret ptr @h
}
"""

# main calls helper, which the second module defines.
MAIN = """
declare i32 @helper(i32)

define i32 @main(i32 %x) {
  %y = call i32 @helper(i32 %x)
  ret i32 %y
}
"""

HELPER = """
define i32 @helper(i32 %x) {
  %y = mul i32 %x, 3
  ret i32 %y
}
"""

# An inline-asm operand that no register satisfies, which instruction selection reports as an
# error diagnostic, and an instruction that the integrated assembler doesn't know.
BAD_CONSTRAINT = """
define i32 @f() {
  %r = call i32 asm "", "={foo}"()
  ret i32 %r
}
"""

BAD_MNEMONIC = """
define void @f() {
  call void asm sideeffect "bogus_mnemonic %eax", ""()
  ret void
}
"""

# An AArch64 intrinsic, which the verifier accepts in any module, but which instruction selection
# for x86-64 can't handle: LLVM reports a fatal error ("Cannot select").
UNSELECTABLE = """
declare i64 @llvm.aarch64.get.fpcr()

define i64 @f() {
  %v = call i64 @llvm.aarch64.get.fpcr()
  ret i64 %v
}
"""


def with_flags(ir, *flags):
    """Adds module flags, given as metadata tuples' contents, to textual IR."""
    names = ", ".join(f"!{i}" for i in range(len(flags)))
    body = "".join(f"!{i} = !{{{flag}}}\n" for i, flag in enumerate(flags))
    return f"{ir}\n!llvm.module.flags = !{{{names}}}\n{body}"


def lines_with(text, *fragments):
    return [line.strip() for line in text.splitlines() if any(f in line for f in fragments)]


def address_code(text):
    """The x86-64 instructions in ADDRESS's function that compute h's address."""
    return lines_with(text, "%eax", "%rax")


def elf_header(obj):
    """(class, data, machine, flags) of an ELF file."""
    assert obj[:4] == b"\x7fELF", obj[:16]
    elf_class, data = obj[4], obj[5]
    endian = "<" if data == 1 else ">"
    (machine,) = struct.unpack_from(endian + "H", obj, 18)
    (flags,) = struct.unpack_from(endian + "I", obj, 48 if elf_class == 2 else 36)
    return elf_class, data, machine, flags


EM_X86_64, EM_AARCH64, EM_RISCV = 62, 183, 243


class OutputTest(CoopTestCase):
    def test_object_formats(self):
        cases = [
            ("x86_64-unknown-linux-gnu", lambda o: elf_header(o)[:3] == (2, 1, EM_X86_64)),
            ("aarch64-unknown-linux-gnu", lambda o: elf_header(o)[:3] == (2, 1, EM_AARCH64)),
            ("aarch64_be-unknown-linux-gnu", lambda o: elf_header(o)[:3] == (2, 2, EM_AARCH64)),
            ("riscv64-unknown-linux-gnu", lambda o: elf_header(o)[:3] == (2, 1, EM_RISCV)),
            ("riscv32-unknown-elf", lambda o: elf_header(o)[:3] == (1, 1, EM_RISCV)),
            # MachO: 64-bit magic, then the CPU type.
            ("x86_64-apple-darwin", lambda o: o[:8] == b"\xcf\xfa\xed\xfe\x07\x00\x00\x01"),
            ("arm64-apple-macosx14.0.0", lambda o: o[:8] == b"\xcf\xfa\xed\xfe\x0c\x00\x00\x01"),
            # COFF: the machine type comes first.
            ("x86_64-pc-windows-msvc", lambda o: o[:2] == b"\x64\x86"),
            ("aarch64-pc-windows-msvc", lambda o: o[:2] == b"\x64\xaa"),
            ("wasm32-unknown-unknown", lambda o: o[:8] == b"\x00asm\x01\x00\x00\x00"),
            ("spirv64-unknown-unknown", lambda o: o[:4] == struct.pack("<I", 0x07230203)),
        ]
        for triple, check in cases:
            with self.subTest(triple=triple):
                response = self.coop.compile([ARITH], target={"triple": triple})
                self.assertTrue(check(response.result), response.result[:16])
                self.assertEqual(response.diagnostics, [])

    def test_assembly(self):
        cases = [
            ("x86_64-unknown-linux-gnu", ["arith:", "imull", "retq"]),
            ("aarch64-unknown-linux-gnu", ["arith:", "madd\tw0, w0, w1, w8", "ret"]),
            ("riscv64-unknown-linux-gnu", ["arith:", "addiw", "ret"]),
            ("wasm32-unknown-unknown", ["arith:", "i32.mul", "end_function"]),
            ("nvptx64-nvidia-cuda", [".visible .func  (.param .b32 func_retval0) arith(",
                                     "mad.lo.s32"]),
        ]
        for triple, fragments in cases:
            with self.subTest(triple=triple):
                out = self.coop.compile(
                    [ARITH], target={"triple": triple}, output_kind=ASM).result
                for fragment in fragments:
                    self.assertIn(fragment, out)

    def test_every_arch(self):
        # An empty function has no virtual registers, which once tripped an alignment check in the
        # hardened build (see build-llvm.sh).
        empty = "define void @empty() {\n  ret void\n}\n"
        for arch in ARCHES:
            for kind in OutputKind:
                with self.subTest(arch=arch, kind=kind.name):
                    try:
                        out = self.coop.compile(
                            [empty, ARITH], target={"triple": arch}, output_kind=kind).result
                    except CoopError as e:
                        # Only NVPTX and XCore lack object writers.
                        self.assertEqual(e.code, ErrorCode.UNSUPPORTED)
                        self.assertIn(arch, ("nvptx", "nvptx64", "xcore"))
                        self.assertEqual(kind, OutputKind.OBJECT)
                        continue
                    self.assertTrue(out)
                    if kind == ASM:
                        self.assertIn("empty", out)
                        self.assertIn("arith", out)

    def test_object_has_symbols(self):
        obj = self.coop.compile([ARITH, ADDRESS], target=X86_64).result
        self.assertIn(b"arith\x00", obj)
        self.assertIn(b"address\x00", obj)

    def test_module_triple(self):
        # A spec without a triple takes the module's.
        ir = 'target triple = "aarch64-unknown-linux-gnu"\n' + ARITH
        obj = self.coop.compile([ir]).result
        self.assertEqual(elf_header(obj)[2], EM_AARCH64)

    def test_cpu_and_features(self):
        # Fused multiply-add needs a CPU or feature that has it.
        fma = """
        define double @f(double %a, double %b, double %c) {
          %r = call double @llvm.fma.f64(double %a, double %b, double %c)
          ret double %r
        }
        """
        plain = self.coop.compile([fma], target=X86_64, output_kind=ASM).result
        self.assertNotIn("vfmadd", plain)
        for spec in ({"cpu": "haswell"}, {"features": "+fma"}):
            with self.subTest(**spec):
                out = self.coop.compile(
                    [fma], target={**X86_64, **spec}, output_kind=ASM).result
                self.assertIn("vfmadd", out)

    def test_linking(self):
        out = self.coop.compile([MAIN, HELPER], target=X86_64, output_kind=ASM).result
        self.assertIn("main:", out)
        self.assertIn("helper:", out)

    def test_bitcode_input(self):
        bc = self.coop.optimize([ARITH], output_format=0).result
        obj = self.coop.compile([bc], target=X86_64).result
        self.assertEqual(obj, self.coop.compile([ARITH], target=X86_64).result)

    def test_deterministic(self):
        first = self.coop.compile([ARITH, ADDRESS], target=X86_64).result
        self.assertEqual(self.coop.compile([ARITH, ADDRESS], target=X86_64).result, first)

    def test_asm_syntax_option(self):
        # LLVM's command-line options apply to every request.
        intel = self.start("-x86-asm-syntax=intel")
        out = intel.compile([ARITH], target=X86_64, output_kind=ASM).result
        self.assertIn(".intel_syntax", out)
        self.assertIn("imul\tedi, esi", out)


class OptionsTest(CoopTestCase):
    def assembly(self, ir, target=X86_64, **options):
        return self.coop.compile([ir], target=target, output_kind=ASM, **options).result

    def test_opt_levels(self):
        outputs = {level: self.assembly(ARITH, opt_level=level) for level in OptLevel}
        # Only optimizing instruction selection folds the addition into a lea.
        self.assertIn("addl\t$7, %eax", outputs[OptLevel.NONE])
        self.assertIn("leal\t7(%rdi), %eax", outputs[OptLevel.DEFAULT])
        self.assertIn("leal\t7(%rdi), %eax", outputs[OptLevel.AGGRESSIVE])

    def test_reloc_models(self):
        static = address_code(self.assembly(ADDRESS, reloc_model=RelocModel.STATIC))
        pic = address_code(self.assembly(ADDRESS, reloc_model=RelocModel.PIC))
        self.assertEqual(static, ["movl\t$h, %eax"])
        self.assertEqual(pic, ["leaq\t.Lh$local(%rip), %rax"])
        # Static is the default for x86-64 Linux; dynamic-no-pic means PIC for x86-64.
        self.assertEqual(address_code(self.assembly(ADDRESS)), static)
        self.assertEqual(
            address_code(self.assembly(ADDRESS, reloc_model=RelocModel.DYNAMIC_NO_PIC)),
            pic)

    def test_reloc_model_from_module(self):
        # As in LTO, the module's PIC level is the default, which the request can override.
        ir = with_flags(ADDRESS, 'i32 8, !"PIC Level", i32 2')
        self.assertEqual(address_code(self.assembly(ir)), ["leaq\t.Lh$local(%rip), %rax"])
        self.assertEqual(address_code(self.assembly(ir, reloc_model=RelocModel.STATIC)),
                         ["movl\t$h, %eax"])
        not_pic = with_flags(ADDRESS, 'i32 8, !"PIC Level", i32 0')
        self.assertEqual(address_code(self.assembly(not_pic)), ["movl\t$h, %eax"])

    def test_code_models(self):
        self.assertEqual(address_code(self.assembly(ADDRESS, code_model=CodeModel.LARGE)),
                         ["movabsq\t$h, %rax"])
        self.assertEqual(address_code(self.assembly(ADDRESS, code_model=CodeModel.SMALL)),
                         ["movl\t$h, %eax"])
        # Large code model from the module, overridden by the request.
        ir = with_flags(ADDRESS, 'i32 1, !"Code Model", i32 4')
        self.assertEqual(address_code(self.assembly(ir)), ["movabsq\t$h, %rax"])
        self.assertEqual(address_code(self.assembly(ir, code_model=CodeModel.SMALL)),
                         ["movl\t$h, %eax"])
        # AArch64's tiny model addresses globals with a single adr.
        aarch64 = {"triple": "aarch64-unknown-linux-gnu"}
        tiny = self.assembly(ADDRESS, target=aarch64, code_model=CodeModel.TINY)
        self.assertEqual(lines_with(tiny, "x0, "), ["adr\tx0, h"])

    def test_sections(self):
        default = lines_with(self.assembly(ADDRESS), ".section")
        self.assertEqual(default, ['.section\t".note.GNU-stack","",@progbits'])
        both = lines_with(
            self.assembly(ADDRESS, function_sections=True, data_sections=True), ".section")
        self.assertIn('.section\t.text.address,"ax",@progbits', both)
        self.assertIn('.section\t.bss.h,"aw",@nobits', both)
        functions = lines_with(
            self.assembly(ADDRESS, function_sections=True, data_sections=False), ".section")
        self.assertIn('.section\t.text.address,"ax",@progbits', functions)
        self.assertFalse(any(".bss.h" in line for line in functions))

    def test_init_array(self):
        # Constructors go in .init_array, as clang puts them, not in .ctors.
        ctor = """
        @llvm.global_ctors = appending global [1 x { i32, ptr, ptr }]
          [{ i32, ptr, ptr } { i32 65535, ptr @init, ptr null }]

        define internal void @init() {
          ret void
        }
        """
        sections = lines_with(self.assembly(ctor), ".section")
        self.assertIn('.section\t.init_array,"aw",@init_array', sections)

    def test_emulated_tls(self):
        # OpenBSD has no native TLS, so the triple's default is emulated TLS (as in clang).
        tls = """
        @t = thread_local global i32 0

        define i32 @get() {
          %v = load i32, ptr @t
          ret i32 %v
        }
        """
        self.assertNotIn("__emutls", self.assembly(tls))
        openbsd = self.assembly(tls, target={"triple": "x86_64-unknown-openbsd"})
        self.assertIn("__emutls_get_address", openbsd)

    def test_target_abi_from_module(self):
        # The RISC-V ABI comes from the module's target-abi flag, and shows in the ELF flags.
        # EF_RISCV_FLOAT_ABI_DOUBLE is 4.
        f = "define void @f() {\n  ret void\n}\n"
        riscv = {"triple": "riscv64-unknown-linux-gnu", "features": "+f,+d"}
        for abi, flags in (("lp64", 0), ("lp64d", 4)):
            with self.subTest(abi=abi):
                ir = with_flags(f, f'i32 1, !"target-abi", !"{abi}"')
                obj = self.coop.compile([ir], target=riscv).result
                self.assertEqual(elf_header(obj)[3], flags)

    def test_ropi_rwpi_on_arm(self):
        arm = {"triple": "thumbv7em-none-eabi"}
        static = self.assembly(ADDRESS, target=arm, reloc_model=RelocModel.STATIC)
        ropi_rwpi = self.assembly(ADDRESS, target=arm, reloc_model=RelocModel.ROPI_RWPI)
        self.assertIn(".Lh$local(sbrel)", ropi_rwpi)
        self.assertNotIn("sbrel", static)
        for model in (RelocModel.ROPI, RelocModel.RWPI):
            self.coop.compile([ADDRESS], target=arm, reloc_model=model)

    def test_spirv_extensions_dont_persist(self):
        # LLVM's SPIR-V backend changes the -spirv-ext option for the vendors AMD and Intel; that
        # mustn't carry over into later requests, but the option's value from coop's command line
        # must stay.
        generic = {"triple": "spirv64-unknown-unknown"}
        before = self.assembly(ARITH, target=generic)
        amd = self.assembly(ARITH, target={"triple": "spirv64-amd-amdhsa"})
        self.assertNotEqual(amd, before)
        self.assertEqual(self.assembly(ARITH, target=generic), before)
        for args in (["-spirv-ext=all"], ["--spirv-ext", "all"]):
            coop = self.start(*args)
            asm = coop.compile([ARITH], target=generic, output_kind=ASM).result
            self.assertNotEqual(asm, before, args)
            coop.compile([ARITH], target={"triple": "spirv64-amd-amdhsa"}, output_kind=ASM)
            coop.compile([ARITH], target={"triple": "spirv64-intel-unknown"}, output_kind=ASM)
            self.assertEqual(coop.compile([ARITH], target=generic, output_kind=ASM).result, asm,
                             args)


# An atomic operation that x86-64 has no instruction for, which code generation expands into a
# compare-and-exchange loop in the IR, before it selects instructions.
NAND = """
define i32 @nand(ptr %p, i32 %v) {
  %r = atomicrmw nand ptr %p, i32 %v seq_cst
  ret i32 %r
}
"""


class FinalModuleTest(CoopTestCase):
    def test_absent(self):
        self.assertIsNone(self.coop.compile([ARITH], target=X86_64).final_module)

    def test_text(self):
        for kind in OutputKind:
            for level in OptLevel:
                with self.subTest(kind=kind.name, level=level.name):
                    response = self.coop.compile(
                        [NAND], target=X86_64, output_kind=kind, opt_level=level,
                        final_module=OutputFormat.TEXT)
                    self.assertIn("define i32 @nand", response.final_module)
                    self.assertIn("cmpxchg", response.final_module)
                    self.assertNotIn("atomicrmw nand", response.final_module)
                    # The output is the same as without the final module.
                    plain = self.coop.compile(
                        [NAND], target=X86_64, output_kind=kind, opt_level=level).result
                    self.assertEqual(response.result, plain)

    def test_after_optimize_step(self):
        options = {"pipeline": "default<O2>", "preserve": ["main"]}
        final = self.coop.compile(
            [MAIN, HELPER], target=X86_64, optimize=options,
            final_module=OutputFormat.TEXT).final_module
        self.assertIn("define i32 @main", final)
        self.assertNotIn("@helper", final)

    def test_bitcode(self):
        # Bitcode loads again, as the same module as the textual IR (Darwin's in a wrapper).
        for triple, magic in (("x86_64-unknown-linux-gnu", b"BC\xc0\xde"),
                              ("arm64-apple-macosx", b"\xde\xc0\x17\x0b")):
            with self.subTest(triple=triple):
                target = {"triple": triple}
                bitcode = self.coop.compile(
                    [NAND], target=target, final_module=OutputFormat.BITCODE).final_module
                self.assertEqual(bitcode[:4], magic)
                text = self.coop.compile(
                    [NAND], target=target, final_module=OutputFormat.TEXT).final_module
                self.assertEqual(self.coop.optimize([bitcode]).result, text)

    def test_every_arch(self):
        # The final module follows the output, at any offset in the response, which the bitcode
        # writer once got wrong (see writeModule); it loads and verifies again.
        for arch in ARCHES:
            for kind in OutputKind:
                with self.subTest(arch=arch, kind=kind.name):
                    try:
                        response = self.coop.compile(
                            [ARITH], target={"triple": arch}, output_kind=kind,
                            final_module=OutputFormat.BITCODE)
                    except CoopError as e:
                        self.assertEqual(e.code, ErrorCode.UNSUPPORTED)
                        continue
                    self.assertIn("define", self.coop.optimize([response.final_module]).result)


class OptimizeStepTest(CoopTestCase):
    def test_optimize_and_compile(self):
        options = {"pipeline": "default<O2>", "preserve": ["main"]}
        out = self.coop.compile(
            [MAIN, HELPER], target=X86_64, optimize=options, output_kind=ASM).result
        # helper was inlined into main, then deleted.
        self.assertIn("main:", out)
        self.assertNotIn("helper", out)
        self.assertIn("leal\t(%rdi,%rdi,2), %eax", out)

    def test_without_optimize(self):
        out = self.coop.compile([MAIN, HELPER], target=X86_64, output_kind=ASM).result
        self.assertIn("callq\thelper", out)

    def test_preserve_warning(self):
        response = self.coop.compile(
            [HELPER], target=X86_64, optimize={"preserve": ["helper", "missing"]})
        self.assertEqual([d.severity for d in response.diagnostics], [Severity.WARNING])
        self.assertIn("'missing'", response.diagnostics[0].message)

    def test_invalid_pipeline(self):
        with self.assertRaises(CoopError) as cm:
            self.coop.compile([ARITH], target=X86_64, optimize={"pipeline": "bogus"})
        self.assertEqual(cm.exception.code, ErrorCode.INVALID_PIPELINE)


class ErrorTest(CoopTestCase):
    def assertError(self, code, pattern, modules=(ARITH,), **kwargs):
        with self.assertRaises(CoopError) as cm:
            self.coop.compile(list(modules), **kwargs)
        self.assertEqual(cm.exception.code, code)
        self.assertRegex(cm.exception.message, pattern)
        return cm.exception

    def test_no_triple(self):
        self.assertError(ErrorCode.INVALID_TARGET_SPEC, "no triple")

    def test_unknown_target(self):
        self.assertError(ErrorCode.UNKNOWN_TARGET, "bogus", target={"triple": "bogus-unknown-none"})

    def test_target_mismatch(self):
        ir = 'target triple = "aarch64-unknown-linux-gnu"\n' + ARITH
        self.assertError(ErrorCode.TARGET_MISMATCH, "triple", modules=[ir], target=X86_64)

    def test_invalid_cpu(self):
        self.assertError(ErrorCode.INVALID_TARGET_SPEC, "'bogus' isn't a CPU",
                         target={**X86_64, "cpu": "bogus"})

    def test_invalid_module(self):
        self.assertError(ErrorCode.INVALID_MODULE, "module 2", modules=[ARITH, "garbage"],
                         target=X86_64)

    def test_no_object_files(self):
        # NVPTX emits only assembly (PTX).
        e = self.assertError(ErrorCode.UNSUPPORTED, "can't emit object files",
                             target={"triple": "nvptx64-nvidia-cuda"})
        self.assertEqual([d.severity for d in e.diagnostics], [Severity.ERROR])

    def test_unsupported_code_models(self):
        # These fail assertions during code generation, and without assertions LLVM quietly
        # compiles them (32-bit x86's large model, and 32-bit PowerPC ELF's medium and large
        # models with PIC).
        cases = [
            ("i386-unknown-linux-gnu", CodeModel.LARGE),
            ("i686-pc-windows-msvc", CodeModel.LARGE),
            ("powerpc-unknown-linux-gnu", CodeModel.MEDIUM),
            ("powerpcle-unknown-linux-gnu", CodeModel.LARGE),
        ]
        for triple, model in cases:
            with self.subTest(triple=triple, model=model.name):
                self.assertError(ErrorCode.UNSUPPORTED, f"the {model.name.lower()} code model",
                                 target={"triple": triple}, code_model=model)
        # AIX is the 32-bit PowerPC that has the large model.
        self.coop.compile([ADDRESS], target={"triple": "powerpc-ibm-aix"},
                          code_model=CodeModel.LARGE)

    def test_unsupported_code_model_from_module(self):
        ir = with_flags(ARITH, 'i32 1, !"Code Model", i32 4')  # large
        self.assertError(ErrorCode.UNSUPPORTED, "large code model", modules=[ir],
                         target={"triple": "i386-unknown-linux-gnu"})

    def test_fatal_code_models(self):
        # LLVM reports fatal errors for these code models when it makes the target machine, which
        # coop leaves to LLVM: usage errors for most targets, but internal errors (which abort)
        # for AArch64, LoongArch, and XCore.
        cases = [
            ("x86_64-unknown-linux-gnu", CodeModel.TINY,
             "target does not support the tiny CodeModel"),
            ("riscv64-unknown-linux-gnu", CodeModel.TINY,
             "Target does not support the tiny CodeModel"),
            ("wasm32-unknown-unknown", CodeModel.KERNEL,
             "Target does not support the kernel CodeModel"),
            ("powerpc64le-unknown-linux-gnu", CodeModel.KERNEL,
             "Target does not support the kernel CodeModel"),
        ]
        internal = [
            ("aarch64-unknown-linux-gnu", CodeModel.KERNEL,
             "Only small, tiny and large code models are allowed on AArch64"),
            ("aarch64-unknown-linux-gnu", CodeModel.MEDIUM,
             "Only small, tiny and large code models are allowed on AArch64"),
            ("aarch64-apple-macosx14.0.0", CodeModel.TINY,
             "tiny code model is only supported on ELF"),
            ("loongarch64-unknown-linux-gnu", CodeModel.TINY,
             "Only small, medium and large code models are allowed on LoongArch"),
            ("loongarch32-unknown-elf", CodeModel.LARGE, "Large code model requires LA64"),
            ("xcore-unknown-unknown", CodeModel.MEDIUM,
             "Target only supports CodeModel Small or Large"),
        ]
        for (triple, model, message), status in (
                [(case, EXIT_FATAL_ERROR) for case in cases] +
                [(case, -signal.SIGABRT) for case in internal]):
            with self.subTest(triple=triple, model=model.name):
                self.assertKnownCrash(
                    lambda coop: coop.compile([ARITH], target={"triple": triple},
                                              code_model=model),
                    message, status)
        # Likewise for one from the module, also in Optimize, which makes a target machine too.
        tiny = with_flags(ARITH, 'i32 1, !"Code Model", i32 0')
        for request in (lambda coop: coop.compile([tiny], target=X86_64),
                        lambda coop: coop.optimize([tiny], target=X86_64)):
            self.assertKnownCrash(request, "target does not support the tiny CodeModel")

    def test_fatal_code_models_in_codegen(self):
        # These code models are fatal errors only when they would matter: AIX has no medium model,
        # for TOC accesses; AArch64's large model has only local-exec TLS; and x32's large model
        # can't call.
        aix = {"triple": "powerpc64-ibm-aix"}
        self.coop.compile([ARITH], target=aix, code_model=CodeModel.MEDIUM)
        self.assertKnownCrash(
            lambda coop: coop.compile([ADDRESS], target=aix, code_model=CodeModel.MEDIUM),
            "Medium code model is not supported on AIX.", status=None)
        tls = """
            @t = external thread_local global i32
            define ptr @f() {
              ret ptr @t
            }
            """
        aarch64 = {"triple": "aarch64-unknown-linux-gnu"}
        self.coop.compile([ADDRESS], target=aarch64, code_model=CodeModel.LARGE)
        self.assertKnownCrash(
            lambda coop: coop.compile([tls], target=aarch64, code_model=CodeModel.LARGE),
            "ELF TLS only supported in small memory model", status=None)
        x32 = {"triple": "x86_64-unknown-linux-gnux32"}
        self.coop.compile([ADDRESS], target=x32, code_model=CodeModel.LARGE)
        self.assertKnownCrash(
            lambda coop: coop.compile([PROLOGUE], target=x32, code_model=CodeModel.LARGE),
            "Cannot select", status=None)

    def test_unsupported_reloc_models(self):
        for model in (RelocModel.ROPI, RelocModel.RWPI, RelocModel.ROPI_RWPI):
            with self.subTest(model=model.name):
                self.assertError(ErrorCode.UNSUPPORTED, "relocation model", target=X86_64,
                                 reloc_model=model)

    def test_unsupported_thread_locals(self):
        # LLVM fails an assertion for these (and without assertions compiles ARM's thread-local
        # variables for Mach-O as for ELF), crashes, or hits unreachable code.
        tls = """
            @t = thread_local global i32 0
            define ptr @f() {
              ret ptr @t
            }
            """
        unused = "@u = internal thread_local global i32 0\n" + ARITH
        cases = [
            ("thumbv7m-apple-macho", tls),
            ("armv7-unknown-linux-gnueabi-macho", tls),
            ("aarch64-unknown-unknown-macho", tls),
            ("aarch64-apple-macosx-elf", tls),
            ("aarch64_be-apple-macosx", tls),
            ("aarch64-unknown-uefi", tls),
            ("x86_64-unknown-uefi", tls),
            ("r600-unknown-unknown", tls),
            ("s390x-ibm-zos", tls),
            ("amdgcn-unknown-openbsd", unused),  # emulated TLS
        ]
        for triple, ir in cases:
            with self.subTest(triple=triple):
                self.assertError(ErrorCode.UNSUPPORTED, "has no thread-local storage", modules=[ir],
                                 target={"triple": triple}, output_kind=ASM)
        # A pipeline can drop the unused ones first.
        self.coop.compile([unused], target={"triple": "thumbv7m-apple-macho"},
                          optimize={"pipeline": "globaldce"})
        # Mach-O and COFF are fine for the operating systems they belong to, and so is emulated
        # TLS for ARM.
        for triple in ("thumbv7m-none-eabi", "armv7-apple-ios", "thumbv7-pc-windows-msvc",
                       "arm64-apple-macosx", "aarch64-pc-windows-msvc", "x86_64-pc-windows-msvc",
                       "armv7-unknown-openbsd-macho"):
            with self.subTest(triple=triple):
                self.coop.compile([tls], target={"triple": triple})

    def test_fatal_reloc_models(self):
        # AIX supports only PIC, which LLVM reports as a fatal usage error.
        self.assertKnownCrash(
            lambda coop: coop.compile([ARITH], target={"triple": "powerpc64-ibm-aix"},
                                      reloc_model=RelocModel.STATIC),
            "invalid relocation model, AIX only supports PIC")

    def test_ropi_rwpi_outside_elf(self):
        # ARM's TargetMachine asserts that ROPI and RWPI are only for ELF; without assertions, it
        # quietly compiles them for Mach-O and COFF.
        for triple in ("armv7-apple-ios", "thumbv7-pc-windows-msvc"):
            for model in (RelocModel.ROPI, RelocModel.RWPI, RelocModel.ROPI_RWPI):
                with self.subTest(triple=triple, model=model.name):
                    self.assertError(ErrorCode.UNSUPPORTED, "relocation model",
                                     target={"triple": triple}, reloc_model=model)

    def test_unsupported_target_abis(self):
        # These targets assert for an ABI name they don't know, and without assertions quietly
        # compile for another ABI.
        cases = [
            ("armv7-unknown-linux-gnueabihf", "bogus"),
            ("mips64el-unknown-linux-gnuabi64", "bogus"),
            ("powerpc64le-unknown-linux-gnu", "lp64d"),
            ("riscv64-unknown-linux-gnu", "bogus"),
        ]
        for triple, abi in cases:
            with self.subTest(triple=triple, abi=abi):
                ir = with_flags(ARITH, f'i32 1, !"target-abi", !"{abi}"')
                self.assertError(ErrorCode.UNSUPPORTED, f"has no ABI '{abi}'", modules=[ir],
                                 target={"triple": triple})
        for triple, abi in (("armv7-unknown-linux-gnueabihf", "aapcs-linux"),
                            ("mips64el-unknown-linux-gnuabi64", "n32"),
                            ("powerpc64le-unknown-linux-gnu", "elfv2"),
                            ("x86_64-unknown-linux-gnu", "anything")):
            with self.subTest(triple=triple, abi=abi):
                ir = with_flags(ARITH, f'i32 1, !"target-abi", !"{abi}"')
                self.coop.compile([ir], target={"triple": triple})

    def test_fatal_target_abis(self):
        # LLVM reports fatal usage errors for these ABIs, which coop leaves to LLVM.
        for triple, abi, message in (
                ("mips-unknown-linux-gnu", "n64", "64-bit code requested on a subtarget"),
                ("riscv64-unknown-linux-gnu", "l64pc128d", "Don't know how to lower this ABI"),
                ("riscv32-unknown-elf", "il32pc64", "Don't know how to lower this ABI")):
            with self.subTest(triple=triple, abi=abi):
                ir = with_flags(ARITH, f'i32 1, !"target-abi", !"{abi}"')
                self.assertKnownCrash(
                    lambda coop: coop.compile([ir], target={"triple": triple}), message)

    def test_target_abi_of_another_target(self):
        # The module's triple is checked before its flags reach the target: PowerPC would assert
        # for RISC-V's ABI.
        ir = with_flags('target triple = "riscv64-unknown-linux-gnu"\n' + ARITH,
                        'i32 1, !"target-abi", !"lp64d"')
        self.assertError(ErrorCode.TARGET_MISMATCH, "triple", modules=[ir],
                         target={"triple": "powerpc64le-unknown-linux-gnu"})

    def test_ilp32e_with_d(self):
        # RISC-V reports a fatal usage error for the ILP32E ABI, which is RV32E's only one, with
        # D, which coop leaves to LLVM.
        rv32 = "riscv32-unknown-elf"
        ilp32e = with_flags(ARITH, 'i32 1, !"target-abi", !"ilp32e"')
        for ir, features in ((ARITH, "+e,+d"), (ilp32e, "+d")):
            with self.subTest(features=features):
                self.assertKnownCrash(
                    lambda coop: coop.compile([ir], target={"triple": rv32, "features": features}),
                    "ILP32E cannot be used with the D ISA extension")
        self.coop.compile([ilp32e], target={"triple": rv32, "features": "+e"})
        self.coop.compile([ARITH], target={"triple": "riscv64-unknown-elf", "features": "+e,+d"})

    def test_fatal_triples(self):
        # Windows on ARM is Thumb only: an ARM-mode function without a prologue is a codegen
        # failure, and one with a prologue a fatal error (or, for big-endian ARM, an assertion
        # in builds that have them). And LLVM has no little-endian AIX. coop leaves both to LLVM.
        for triple in ("armv7-pc-windows-msvc", "arm-w64-windows-gnu"):
            with self.subTest(triple=triple):
                self.assertError(ErrorCode.CODEGEN_FAILURE, "does not support ARM mode",
                                 target={"triple": triple})
                self.assertKnownCrash(
                    lambda coop: coop.compile([PROLOGUE], target={"triple": triple}),
                    "No SEH Opcode for instruction", status=None)
        self.assertKnownCrash(
            lambda coop: coop.compile([PROLOGUE], target={"triple": "armeb-pc-windows-msvc"}),
            status=None)
        self.assertKnownCrash(
            lambda coop: coop.compile([ARITH], target={"triple": "powerpc64le-ibm-aix"}),
            "cannot create AIX PPC Assembly Printer for a little-endian target", status=None)
        self.coop.compile([PROLOGUE], target={"triple": "thumbv7-pc-windows-msvc"})

    def test_bad_inline_asm_constraint(self):
        for kind in OutputKind:
            with self.subTest(kind=kind.name):
                e = self.assertError(ErrorCode.CODEGEN_FAILURE, r"constraint '\{foo\}'",
                                     modules=[BAD_CONSTRAINT], target=X86_64, output_kind=kind)
                self.assertEqual([d.severity for d in e.diagnostics], [Severity.ERROR])

    def test_bad_inline_asm_instruction(self):
        e = self.assertError(ErrorCode.CODEGEN_FAILURE, "invalid instruction mnemonic",
                             modules=[BAD_MNEMONIC], target=X86_64)
        self.assertIn("bogus_mnemonic", e.diagnostics[0].message)
        self.assertFalse(e.message.endswith("\n"))

    def test_fatal_error_is_a_crash(self):
        with self.assertRaises(CoopCrash) as cm:
            self.coop.compile([UNSELECTABLE], target=X86_64)
        self.assertNotEqual(cm.exception.returncode, 0)
        self.assertIn("LLVM ERROR: Cannot select", cm.exception.stderr)
        # A new process carries on (the protocol is stateless).
        self.assertTrue(self.start().compile([ARITH], target=X86_64).result)


class DecodingTest(CoopTestCase):
    def assert_malformed(self, body, fragment=None):
        with self.assertRaises(CoopError) as cm:
            self.coop.request(body, None)
        self.assertEqual(cm.exception.code, ErrorCode.MALFORMED_REQUEST)
        if fragment:
            self.assertIn(fragment, cm.exception.message)

    @staticmethod
    def decode_result(d):
        return d.bytes(), d.option(Decoder.bytes)

    def test_valid_body(self):
        self.coop.request(compile_body([ARITH], target=X86_64), self.decode_result)

    def test_no_modules(self):
        self.assert_malformed(compile_body([], target=X86_64), "at least one module")

    def test_invalid_enums(self):
        # codegen_options ends with four enums and two absent option<bool>s, and the request with
        # the final_module option.
        for index, value, name in ((-7, 2, "output kind"), (-6, 4, "optimization level"),
                                   (-5, 7, "relocation model"), (-4, 6, "code model")):
            with self.subTest(name=name):
                body = bytearray(compile_body([ARITH], target=X86_64))
                body[index] = value
                self.assert_malformed(bytes(body), f"invalid {name} {value}")

    def test_invalid_option_bools(self):
        # Without the two absent option<bool>s and the absent final_module that end it.
        body = compile_body([ARITH], target=X86_64)[:-3]
        self.assert_malformed(body + b"\x01\x02\x00\x00", "invalid bool 2")
        self.assert_malformed(body + b"\x00\x01\x02\x00", "invalid bool 2")
        self.assert_malformed(body + b"\x03\x00\x00", "invalid option tag 3")

    def test_invalid_final_module(self):
        body = compile_body([ARITH], target=X86_64)[:-1]
        self.assert_malformed(body + b"\x02", "invalid option tag 2")
        self.assert_malformed(body + b"\x01\x02", "invalid final module format 2")

    def test_invalid_optimize_tag(self):
        e = encode_modules(Encoder().u8(RequestKind.COMPILE), [ARITH])
        encode_target_spec(e, **X86_64)
        e.u8(2)
        self.assert_malformed(e.build(), "invalid option tag 2")

    def test_truncated(self):
        body = compile_body(
            [MAIN, HELPER], target={**X86_64, "cpu": "haswell"},
            optimize={"pipeline": "default<O2>", "preserve": ["main"], "inliner_threshold": 50},
            output_kind=ASM, reloc_model=RelocModel.PIC, code_model=CodeModel.SMALL,
            function_sections=True, data_sections=False, final_module=OutputFormat.TEXT)
        self.coop.request(body, self.decode_result)
        for length in range(1, len(body)):
            self.assert_malformed(body[:length])

    def test_bytes_left_over(self):
        self.assert_malformed(compile_body([ARITH], target=X86_64) + b"\x00", "1 bytes left over")
