"""Tests of the protocol's foundation: framing, error responses, process lifecycle, the command
line, crash reporting, and the Info request."""

import os
import random
import signal
import struct
import time

from coop_client import (
    EXIT_EOF, EXIT_FATAL_ERROR, EXIT_STARTUP_FAILURE, EXIT_STREAM_FAILURE, PROTOCOL_VERSION,
    CoopCrash, CoopError, Decoder, Encoder, ErrorCode, RequestKind)
from harness import CoopTestCase, ubsan_reports

INFO = bytes([RequestKind.INFO])


class InfoTest(CoopTestCase):
    def test_fields(self):
        info = self.coop.info()
        self.assertEqual(info["protocol_version"], PROTOCOL_VERSION)
        # A valid Racket version (as in scripts/ci/check-version.sh), which the Rhombus packages'
        # versions have to be.
        self.assertRegex(info["coop_version"], r"^(0|[1-9]\d*)\.(0|[1-9]\d?)(\.[1-9]\d{0,2})?$")
        self.assertRegex(info["llvm_version"], r"^23\.\d+\.\d+")
        for key in ("process_triple", "default_target_triple"):
            self.assertRegex(info[key], r"^[a-z0-9_]+-[^-]+-[^-]+", key)
        self.assertNotEqual(info["host_cpu"], "")
        features = info["host_features"]
        for feature in features:
            self.assertRegex(feature, r"^[+-][^+-]")
        names = [feature[1:] for feature in features]
        self.assertEqual(names, sorted(names))
        self.assertEqual(len(names), len(set(names)))

    def test_no_diagnostics(self):
        response = self.coop.request(INFO, _skip_rest)
        self.assertEqual(response.diagnostics, [])

    def test_frozen_prefix(self):
        # The part of Info that every version must keep: status, diagnostics, protocol version.
        d = Decoder(self.coop.exchange(INFO))
        self.assertEqual(d.u8(), 0)
        self.assertEqual(d.u32(), 0)
        self.assertEqual(d.u32(), PROTOCOL_VERSION)

    def test_same_in_every_process(self):
        self.assertEqual(self.coop.info(), self.start().info())


def _skip_rest(d):
    d.offset = len(d.data)


class LifecycleTest(CoopTestCase):
    def test_eof_at_start(self):
        self.assertEqual(self.coop.close(), EXIT_EOF)
        self.assertEqual(self.coop.proc.stdout.closed, True)

    def test_eof_after_requests(self):
        self.coop.info()
        self.coop.info()
        self.assertEqual(self.coop.close(), EXIT_EOF)
        self.assertEqual(self.coop.stderr(), "")

    def test_many_requests(self):
        first = self.coop.info()
        for _ in range(1000):
            self.assertEqual(self.coop.info(), first)
        self.assertEqual(self.coop.close(), EXIT_EOF)

    def test_eof_in_length(self):
        self.coop.info()
        self.coop.send_raw(b"\x01\x00")
        self.assertEqual(self.coop.close(), EXIT_STREAM_FAILURE)
        self.assertIn("EOF in the length of a frame", self.coop.stderr())

    def test_eof_in_body(self):
        self.coop.send_raw(struct.pack("<I", 10) + b"\x01\x02\x03")
        self.assertEqual(self.coop.close(), EXIT_STREAM_FAILURE)
        self.assertIn("EOF in the body of a frame (after 3 of 10 bytes)", self.coop.stderr())

    def test_huge_length_then_eof(self):
        # coop must wait for the bytes without allocating 4 GiB up front.
        self.coop.send_raw(struct.pack("<I", 0xFFFFFFFF) + b"\x01" * 100)
        start = time.monotonic()
        self.assertEqual(self.coop.close(), EXIT_STREAM_FAILURE)
        self.assertLess(time.monotonic() - start, 10)
        self.assertIn("after 100 of 4294967295 bytes", self.coop.stderr())

    def test_client_closes_stdout(self):
        self.coop.proc.stdout.close()
        self.coop.send_frame(INFO)
        self.assertEqual(self.coop.close(), EXIT_STREAM_FAILURE)
        self.assertIn("stdout", self.coop.stderr())

    def test_byte_at_a_time(self):
        frame = struct.pack("<I", len(INFO)) + INFO
        for _ in range(3):
            for b in frame:
                self.coop.send_raw(bytes([b]))
                time.sleep(0.001)
            self.assertEqual(Decoder(self.coop.read_frame()).u8(), 0)

    def test_large_body(self):
        # Larger than coop's first allocation for a body (1 MiB), so the buffer has to grow.
        body = INFO + bytes(range(256)) * (3 * 4096 + 17)
        with self.assertRaises(CoopError) as cm:
            self.coop.request(body, None)
        self.assertEqual(cm.exception.code, ErrorCode.MALFORMED_REQUEST)
        self.assertIn(f"{len(body) - 1} bytes left over", cm.exception.message)
        self.coop.info()


class ErrorResponseTest(CoopTestCase):
    def assertError(self, body, code, pattern=None):
        with self.assertRaises(CoopError) as cm:
            self.coop.request(body, None)
        self.assertEqual(cm.exception.code, code)
        self.assertEqual(cm.exception.diagnostics, [])
        if pattern is not None:
            self.assertRegex(cm.exception.message, pattern)
        # The stream is still in sync.
        self.assertEqual(self.coop.info()["protocol_version"], PROTOCOL_VERSION)
        return cm.exception

    def test_empty_body(self):
        self.assertError(b"", ErrorCode.MALFORMED_REQUEST, "empty")

    def test_unknown_kinds(self):
        for kind in (0, 6, 7, 99, 255):
            with self.subTest(kind=kind):
                self.assertError(bytes([kind]), ErrorCode.UNKNOWN_REQUEST_KIND,
                                 rf"\b{kind}\b")

    def test_unknown_kind_with_fields(self):
        self.assertError(bytes([200]) + b"whatever follows", ErrorCode.UNKNOWN_REQUEST_KIND)

    def test_bytes_left_over(self):
        self.assertError(INFO + b"\x00", ErrorCode.MALFORMED_REQUEST,
                         r"at offset 1: 1 bytes left over")
        self.assertError(INFO + b"\x00" * 7, ErrorCode.MALFORMED_REQUEST, "7 bytes left over")

    def test_garbage(self):
        rng = random.Random(1234)
        for _ in range(500):
            body = bytes(rng.randrange(256) for _ in range(rng.randrange(1, 64)))
            if body == INFO:
                continue
            try:
                self.coop.request(body, _skip_rest)
            except CoopError as e:
                # The target queries can get as far as resolving a target spec.
                self.assertIn(e.code, (ErrorCode.MALFORMED_REQUEST, ErrorCode.UNKNOWN_REQUEST_KIND,
                                       ErrorCode.UNKNOWN_TARGET, ErrorCode.INVALID_TARGET_SPEC))
        self.coop.info()


class CommandLineTest(CoopTestCase):
    def test_version_goes_to_stderr(self):
        coop = self.start("-version")
        self.assertEqual(coop.proc.stdout.read(), b"")
        self.assertEqual(coop.close(), 0)
        self.assertIn("LLVM version", coop.stderr())

    def test_help_goes_to_stderr(self):
        coop = self.start("-help")
        self.assertEqual(coop.proc.stdout.read(), b"")
        self.assertEqual(coop.close(), 0)
        self.assertIn("coop: Codegen Out Of Process", coop.stderr())

    def test_licenses(self):
        coop = self.start("-licenses")
        notices = coop.proc.stdout.read().decode()
        self.assertEqual(coop.close(), 0)
        license_path = os.path.join(os.path.dirname(__file__), "..", "LICENSE")
        with open(license_path, encoding="utf-8") as f:
            self.assertIn(f.read(), notices)
        for text in ("Apache License", "LLVM Exceptions", "Henry Spencer", "xxHash",
                     "Unicode, Inc."):
            self.assertIn(text, notices)
        # Musl builds (the release and hardened presets on Linux) link mimalloc too.
        musl = self.coop.info()["process_triple"].endswith("-musl")
        self.assertEqual("Rich Felker" in notices, musl)
        self.assertEqual("Daan Leijen" in notices, musl)

    def test_unknown_option(self):
        coop = self.start("-no-such-option")
        self.assertEqual(coop.close(), EXIT_STARTUP_FAILURE)
        self.assertIn("no-such-option", coop.stderr())

    def test_llvm_option(self):
        coop = self.start("-x86-asm-syntax=intel", "-stats")
        self.assertEqual(coop.info()["protocol_version"], PROTOCOL_VERSION)
        self.assertEqual(coop.close(), EXIT_EOF)

    def test_stdout_is_protected(self):
        coop = self.start("-coop-test-hook=stdout")
        for _ in range(3):
            self.assertEqual(coop.info()["protocol_version"], PROTOCOL_VERSION)
        self.assertEqual(coop.close(), EXIT_EOF)
        stderr = coop.stderr()
        self.assertEqual(stderr.count("coop-test-hook: C stdio\n"), 3)
        self.assertEqual(stderr.count("coop-test-hook: llvm::outs()\n"), 3)


class CrashTest(CoopTestCase):
    def assertCrash(self, coop):
        with self.assertRaises(CoopCrash) as cm:
            coop.info()
        return cm.exception

    def test_fatal_error(self):
        crash = self.assertCrash(self.start("-coop-test-hook=fatal-error"))
        self.assertEqual(crash.returncode, EXIT_FATAL_ERROR)
        self.assertIn("LLVM ERROR: coop-test-hook: fatal error", crash.stderr)

    def test_abort(self):
        crash = self.assertCrash(self.start("-coop-test-hook=abort"))
        self.assertEqual(crash.returncode, -signal.SIGABRT)
        self.assertIn("coop-test-hook=abort", crash.stderr)  # from LLVM's stack-trace preamble

    def test_ubsan(self):
        # Builds with the UBSan runtime report and exit, trapping builds die by a signal, and the
        # others don't notice.
        coop = self.start("-coop-test-hook=ubsan", expect_ubsan=True)
        try:
            coop.info()
        except CoopCrash as crash:
            if crash.returncode > 0:
                self.assertEqual(crash.returncode, 4)
                self.assertTrue(ubsan_reports(crash.stderr), crash.stderr)
                self.assertIn("signed integer overflow", crash.stderr)
            else:
                self.assertIn(-crash.returncode, (signal.SIGILL, signal.SIGTRAP), crash.stderr)
        else:
            self.assertEqual(ubsan_reports(coop.stderr()), [])
