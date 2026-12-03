"""Stress tests: large modules, frames, and responses; many modules and diagnostics in one request;
many requests of every kind in one process; and memory staying flat across requests."""

import subprocess

from coop_client import CoopError, ErrorCode, OutputFormat, OutputKind, RequestKind, Severity
from harness import CoopTestCase

X86_64 = {"triple": "x86_64-unknown-linux-gnu"}
AARCH64 = {"triple": "aarch64-unknown-linux-gnu"}

SMALL = """define i32 @f(i32 %x) {
  %y = add i32 %x, 1
  ret i32 %y
}
"""

# How much a process's resident memory may grow while it repeats requests it has made before.
# Leaks would grow it by much more over the many repetitions below; allocators keep some slack.
ALLOWED_GROWTH = 16 << 20


def proc_status_bytes(pid, field):
    """Returns a field of Linux's /proc/<pid>/status that's in kB, in bytes, or None."""
    try:
        with open(f"/proc/{pid}/status") as f:
            for line in f:
                if line.startswith(field + ":"):
                    return int(line.split()[1]) * 1024
    except OSError:
        pass
    return None


def resident_bytes(pid):
    """Returns the resident memory of process pid, in bytes, or None if there's no way to tell."""
    rss = proc_status_bytes(pid, "VmRSS")
    if rss is not None:
        return rss
    try:
        out = subprocess.run(["ps", "-o", "rss=", "-p", str(pid)], capture_output=True,
                             text=True, check=True).stdout
        return int(out.strip()) * 1024
    except (OSError, subprocess.CalledProcessError, ValueError):
        return None


def many_functions(n):
    return "".join(
        f"define i32 @f{i}(i32 %x) {{\n  %y = mul i32 %x, {i}\n  %z = add i32 %y, {i + 1}\n"
        f"  ret i32 %z\n}}\n"
        for i in range(n))


def big_constant(size):
    """A module defining a constant of size bytes, and the bytes."""
    data = (b"COOP" + bytes(range(ord("A"), ord("Z") + 1)) * 2)[:50] * (size // 50)
    return f'@big = constant [{len(data)} x i8] c"{data.decode()}"\n', data


class MemoryTestCase(CoopTestCase):
    def resident(self):
        rss = resident_bytes(self.coop.proc.pid)
        if rss is None:
            self.skipTest("can't measure a process's resident memory here")
        return rss

    def peak_resident(self):
        """The process's peak resident memory so far, or None where it can't be had (only Linux
        has it). Unlike the current resident memory, it doesn't depend on when the allocator
        returns free memory to the system (mimalloc, in musl builds, does so lazily)."""
        return proc_status_bytes(self.coop.proc.pid, "VmHWM")

    def assert_flat(self, before, after, what):
        self.assertLess(after - before, ALLOWED_GROWTH,
                        f"{what}: resident memory grew from {before >> 20} MiB to "
                        f"{after >> 20} MiB")


class ManyRequestsTest(MemoryTestCase):
    def round(self):
        """Makes one request of every kind (and an error response and a malformed request), and
        returns what came back."""
        c = self.coop
        results = [
            c.info(), c.list_targets(), c.describe_target(**AARCH64),
            c.optimize([SMALL], pipeline="default<O2>", output_format=OutputFormat.BITCODE).result,
            c.optimize([SMALL], target=X86_64, pipeline="default<O3>").result,
            c.compile([SMALL], target=X86_64, optimize={"pipeline": "default<O2>"}).result,
            c.compile([SMALL], target=AARCH64, output_kind=OutputKind.ASSEMBLY).result,
        ]
        for body, code in ((None, ErrorCode.INVALID_PIPELINE),
                           (bytes([RequestKind.COMPILE, 7]), ErrorCode.MALFORMED_REQUEST)):
            with self.assertRaises(CoopError) as cm:
                if body is None:
                    c.optimize([SMALL], pipeline="no-such-pass")
                else:
                    c.request(body, None)
            self.assertEqual(cm.exception.code, code)
        return results

    def test_every_kind(self):
        first = self.round()
        for _ in range(30):
            self.assertEqual(self.round(), first)
        before = self.resident()
        for _ in range(300):
            self.assertEqual(self.round(), first)
        self.assert_flat(before, self.resident(), "300 rounds of requests")


class LargeTest(MemoryTestCase):
    def test_many_functions(self):
        n = 3000
        bitcode = self.coop.optimize([many_functions(n)], pipeline="default<O2>",
                                     output_format=OutputFormat.BITCODE).result
        obj = self.coop.compile([bitcode], target=X86_64).result
        self.assertTrue(obj.startswith(b"\x7fELF"))
        for i in (0, n // 2, n - 1):
            self.assertIn(f"\0f{i}\0".encode(), obj)
        asm = self.coop.compile([bitcode], target=AARCH64, output_kind=OutputKind.ASSEMBLY).result
        self.assertEqual(asm.count("\tret\n"), n)

    def test_large_frames(self):
        # Larger than the 16 MiB that coop's buffers keep between requests, in every direction:
        # a large request (textual IR), a large response (its bitcode), a large request
        # (the bitcode), and a large response (the object file).
        size = 24 << 20
        text, data = big_constant(size)
        peaks = []
        for i in range(5):
            bitcode = self.coop.optimize([text], output_format=OutputFormat.BITCODE).result
            self.assertGreater(len(bitcode), size)
            obj = self.coop.compile([bitcode], target=X86_64).result
            self.assertIn(data, obj)
            self.coop.info()
            peaks.append(self.peak_resident())
        # The first two rounds set the high-water mark (the second one's is ~30 MB higher, from
        # how the first left the heap); later ones reuse their memory.
        if peaks[0] is not None:
            self.assert_flat(peaks[1], peaks[-1], "rounds of 24 MiB requests (peak)")

    def test_many_modules(self):
        # Module i defines g<i>, which calls g<i-1> from the module before it.
        n = 300
        modules = ["define i32 @g0(i32 %x) {\n  ret i32 %x\n}\n"]
        for i in range(1, n):
            modules.append(
                f"declare i32 @g{i - 1}(i32)\n\ndefine i32 @g{i}(i32 %x) {{\n"
                f"  %y = call i32 @g{i - 1}(i32 %x)\n  %z = add i32 %y, 1\n  ret i32 %z\n}}\n")
        out = self.coop.optimize(modules, pipeline="default<O2>", preserve=[f"g{n - 1}"]).result
        # Everything is inlined into the one function that's kept.
        self.assertIn(f"define i32 @g{n - 1}(i32 %x)", out)
        self.assertIn(f"add i32 %x, {n - 1}", out)
        self.assertNotIn("@g0", out)

    def test_many_diagnostics(self):
        n = 20000
        response = self.coop.optimize([SMALL], preserve=[f"missing{i}" for i in range(n)])
        self.assertEqual(len(response.diagnostics), n)
        self.assertTrue(all(d.severity == Severity.WARNING for d in response.diagnostics))
        self.assertIn("'missing19999'", response.diagnostics[-1].message)

    def test_large_and_small_requests(self):
        # Small requests after a large one still work, and a process that has handled a large
        # request handles more of them.
        text, _ = big_constant(20 << 20)
        for _ in range(2):
            self.coop.compile([text], target=AARCH64)
            for _ in range(20):
                self.coop.compile([SMALL], target=AARCH64)
        self.assertEqual(self.coop.close(), 0)

