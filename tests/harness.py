"""The fixture of coop's end-to-end tests: starts coop processes (the executable named by the COOP
environment variable), and fails any test whose coop printed a UBSan report."""

import os
import unittest

from coop_client import EXIT_FATAL_ERROR, Coop, CoopCrash

UBSAN_MARKER = "runtime error:"


def coop_path():
    path = os.environ.get("COOP")
    if not path:
        raise RuntimeError("Set COOP to the coop executable to test (CTest does)")
    return path


def ubsan_reports(stderr):
    """Returns the lines of stderr that are UBSan reports."""
    return [line for line in stderr.splitlines() if UBSAN_MARKER in line]


class CoopTestCase(unittest.TestCase):
    """A test case with self.coop, a coop process started without arguments, and self.start()
    to start more. At the end of a test, every process still running is told to exit, and any
    UBSan report on a process's stderr fails the test (unless the test expected one)."""

    def setUp(self):
        self.coop = self.start()

    def start(self, *args, expect_ubsan=False):
        coop = Coop(coop_path(), args)
        coop.expect_ubsan = expect_ubsan
        self.addCleanup(self._finish, coop)
        return coop

    def assertKnownCrash(self, request, message=None, status=EXIT_FATAL_ERROR):
        """Checks that request(coop) crashes a new coop process, as docs/protocol.md says it does
        (for one of the fatal errors that coop leaves to LLVM): with LLVM's message, if given,
        and with the exit status of a fatal usage error, unless status is None."""
        coop = self.start()
        with self.assertRaises(CoopCrash) as cm:
            request(coop)
        crash = cm.exception
        if message is not None:
            self.assertIn("LLVM ERROR: " + message, crash.stderr)
        if status is not None:
            self.assertEqual(crash.returncode, status, crash.stderr[-4000:])
        return crash

    def _finish(self, coop):
        try:
            coop.wait(timeout=60)
            if not coop.expect_ubsan and ubsan_reports(coop.stderr()):
                self.fail("coop printed a UBSan report:\n" + coop.stderr()[-8000:])
        finally:
            coop.dispose()
