"""A client for coop's protocol, written from docs/protocol.md (not from the C++), so that the
tests double-check the spec against the implementation. Standard library only."""

import enum
import struct
import subprocess
import tempfile

PROTOCOL_VERSION = 1


class RequestKind(enum.IntEnum):
    INFO = 1
    LIST_TARGETS = 2
    DESCRIBE_TARGET = 3
    OPTIMIZE = 4
    COMPILE = 5


class Severity(enum.IntEnum):
    ERROR = 0
    WARNING = 1
    REMARK = 2
    NOTE = 3


class ErrorCode(enum.IntEnum):
    MALFORMED_REQUEST = 1
    UNKNOWN_REQUEST_KIND = 2
    RESPONSE_TOO_LARGE = 3
    INVALID_MODULE = 4
    LINK_FAILURE = 5
    VERIFICATION_FAILURE = 6
    UNKNOWN_TARGET = 7
    INVALID_TARGET_SPEC = 8
    TARGET_MISMATCH = 9
    INVALID_PIPELINE = 10
    CODEGEN_FAILURE = 11
    UNSUPPORTED = 12
    OPTIMIZATION_FAILURE = 13
    INTERNAL_ERROR = 255


class ObjectFormat(enum.IntEnum):
    UNKNOWN = 0
    COFF = 1
    DXCONTAINER = 2
    ELF = 3
    GOFF = 4
    MACHO = 5
    SPIRV = 6
    WASM = 7
    XCOFF = 8


class OutputFormat(enum.IntEnum):
    BITCODE = 0
    TEXT = 1


class OutputKind(enum.IntEnum):
    OBJECT = 0
    ASSEMBLY = 1


class OptLevel(enum.IntEnum):
    NONE = 0
    LESS = 1
    DEFAULT = 2
    AGGRESSIVE = 3


class RelocModel(enum.IntEnum):
    DEFAULT = 0
    STATIC = 1
    PIC = 2
    DYNAMIC_NO_PIC = 3
    ROPI = 4
    RWPI = 5
    ROPI_RWPI = 6


class CodeModel(enum.IntEnum):
    DEFAULT = 0
    TINY = 1
    SMALL = 2
    KERNEL = 3
    MEDIUM = 4
    LARGE = 5


# Exit statuses.
EXIT_EOF = 0
EXIT_STARTUP_FAILURE = 1
EXIT_STREAM_FAILURE = 2
EXIT_FATAL_ERROR = 3


class DecodeError(Exception):
    """A response doesn't decode as the spec says it should."""


class Encoder:
    def __init__(self):
        self.parts = []

    def u8(self, v):
        self.parts.append(struct.pack("<B", v))
        return self

    def u32(self, v):
        self.parts.append(struct.pack("<I", v))
        return self

    def i32(self, v):
        self.parts.append(struct.pack("<i", v))
        return self

    def u64(self, v):
        self.parts.append(struct.pack("<Q", v))
        return self

    def bool(self, v):
        return self.u8(1 if v else 0)

    def bytes(self, v):
        self.u32(len(v))
        self.parts.append(bytes(v))
        return self

    def string(self, v):
        return self.bytes(v.encode("utf-8"))

    def list(self, items, encode_item):
        self.u32(len(items))
        for item in items:
            encode_item(self, item)
        return self

    def option(self, v, encode_value):
        if v is None:
            return self.u8(0)
        self.u8(1)
        encode_value(self, v)
        return self

    def raw(self, data):
        self.parts.append(bytes(data))
        return self

    def build(self):
        return b"".join(self.parts)


class Decoder:
    def __init__(self, data):
        self.data = data
        self.offset = 0

    def _take(self, n, what):
        if n > len(self.data) - self.offset:
            raise DecodeError(f"{what} at offset {self.offset}: needs {n} bytes, "
                              f"{len(self.data) - self.offset} remain")
        chunk = self.data[self.offset:self.offset + n]
        self.offset += n
        return chunk

    def u8(self):
        return self._take(1, "u8")[0]

    def u32(self):
        return struct.unpack("<I", self._take(4, "u32"))[0]

    def i32(self):
        return struct.unpack("<i", self._take(4, "i32"))[0]

    def u64(self):
        return struct.unpack("<Q", self._take(8, "u64"))[0]

    def bool(self):
        v = self.u8()
        if v > 1:
            raise DecodeError(f"invalid bool {v}")
        return v == 1

    def bytes(self):
        return self._take(self.u32(), "bytes")

    def string(self):
        # Lenient, as the spec recommends.
        return self.bytes().decode("utf-8", errors="replace")

    def list(self, decode_item):
        return [decode_item(self) for _ in range(self.u32())]

    def option(self, decode_value):
        tag = self.u8()
        if tag > 1:
            raise DecodeError(f"invalid option tag {tag}")
        return decode_value(self) if tag == 1 else None

    def finish(self):
        if self.offset != len(self.data):
            raise DecodeError(f"{len(self.data) - self.offset} bytes left over in a response")


class Diagnostic:
    def __init__(self, severity, message):
        self.severity = severity
        self.message = message

    def __repr__(self):
        return f"Diagnostic({self.severity.name}, {self.message!r})"


class CoopError(Exception):
    """An error response."""

    def __init__(self, code, message, diagnostics):
        super().__init__(f"{code.name}: {message}")
        self.code = code
        self.message = message
        self.diagnostics = diagnostics


class CoopCrash(Exception):
    """The process ended while a request was in flight."""

    def __init__(self, returncode, stderr):
        tail = stderr[-4000:]
        super().__init__(f"coop died (exit status {returncode}); stderr ends with:\n{tail}")
        self.returncode = returncode
        self.stderr = stderr


class Response:
    def __init__(self, diagnostics, result):
        self.diagnostics = diagnostics
        self.result = result


def decode_diagnostic(d):
    return Diagnostic(Severity(d.u8()), d.string())


def encode_target_spec(e, triple=None, cpu="", features=""):
    """Appends a target_spec to an Encoder."""
    e.option(triple, Encoder.string)
    e.string(cpu)
    e.string(features)
    return e


def encode_modules(e, modules, link_only_needed=False):
    """Appends a modules structure to an Encoder; modules are bytes or str (textual IR)."""
    e.list([m.encode("utf-8") if isinstance(m, str) else m for m in modules], Encoder.bytes)
    e.bool(link_only_needed)
    return e


def encode_optimize_options(e, pipeline="", preserve=None, loop_interleaving=None,
                            loop_unrolling=None, merge_functions=None, inliner_threshold=None):
    """Appends an optimize_options structure to an Encoder; None means absent."""
    e.string(pipeline)
    e.option(preserve, lambda e, names: e.list(names, Encoder.string))
    for flag in (loop_interleaving, loop_unrolling, merge_functions):
        e.option(flag, Encoder.bool)
    e.option(inliner_threshold, Encoder.i32)
    return e


def optimize_body(modules, link_only_needed=False, target=None, output_format=OutputFormat.TEXT,
                  **options):
    """Encodes an Optimize request; target is None or a dict of encode_target_spec's keyword
    arguments, and options are encode_optimize_options's."""
    e = encode_modules(Encoder().u8(RequestKind.OPTIMIZE), modules, link_only_needed)
    e.option(target, lambda e, t: encode_target_spec(e, **t))
    encode_optimize_options(e, **options)
    e.u8(output_format)
    return e.build()


def encode_codegen_options(e, output_kind=OutputKind.OBJECT, opt_level=OptLevel.DEFAULT,
                           reloc_model=RelocModel.DEFAULT, code_model=CodeModel.DEFAULT,
                           function_sections=None, data_sections=None):
    """Appends a codegen_options structure to an Encoder; None means absent."""
    e.u8(output_kind).u8(opt_level).u8(reloc_model).u8(code_model)
    e.option(function_sections, Encoder.bool)
    e.option(data_sections, Encoder.bool)
    return e


def compile_body(modules, link_only_needed=False, target=None, optimize=None, final_module=None,
                 **codegen):
    """Encodes a Compile request; target is a dict of encode_target_spec's keyword arguments
    (None for a spec without a triple, CPU, or features), optimize is None or a dict of
    encode_optimize_options's, final_module is None or an OutputFormat, and codegen holds
    encode_codegen_options's."""
    e = encode_modules(Encoder().u8(RequestKind.COMPILE), modules, link_only_needed)
    encode_target_spec(e, **(target or {}))
    e.option(optimize, lambda e, o: encode_optimize_options(e, **o))
    encode_codegen_options(e, **codegen)
    e.option(final_module, Encoder.u8)
    return e.build()


def decode_target(d):
    return {"name": d.string(), "description": d.string(), "has_target_machine": d.bool()}


def decode_target_description(d):
    return {
        "triple": d.string(),
        "target_name": d.string(),
        "object_format": ObjectFormat(d.u8()),
        "data_layout": d.string(),
        "pointer_size": d.u32(),
        "little_endian": d.bool(),
        "cpu": d.string(),
        "enabled_features": d.list(Decoder.string),
        "cpus": d.list(Decoder.string),
        "features": d.list(lambda d: {"name": d.string(), "description": d.string()}),
    }


class Coop:
    """A coop process. Its stderr goes to a temporary file, which can't fill up and block it."""

    def __init__(self, path, args=(), env=None):
        self.path = path
        self._stderr = tempfile.TemporaryFile()
        self.proc = subprocess.Popen(
            [path, *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self._stderr,
            env=env)
        self.returncode = None

    # Raw frames.

    def send_frame(self, body):
        self.send_raw(struct.pack("<I", len(body)) + body)

    def send_raw(self, data):
        self.proc.stdin.write(data)
        self.proc.stdin.flush()

    def read_frame(self):
        """Returns a response body, or None if stdout ended cleanly before one."""
        header = self.proc.stdout.read(4)
        if len(header) == 0:
            return None
        if len(header) < 4:
            raise DecodeError("stdout ended in a frame's length")
        (length,) = struct.unpack("<I", header)
        body = self.proc.stdout.read(length)
        if len(body) < length:
            raise DecodeError("stdout ended in a frame's body")
        return body

    def exchange(self, body):
        """Sends one request body and returns its response body, raising CoopCrash if the
        process dies first."""
        try:
            self.send_frame(body)
            response = self.read_frame()
        except BrokenPipeError:
            response = None
        if response is None:
            raise CoopCrash(self.wait(), self.stderr())
        return response

    # Decoded requests.

    def request(self, body, decode_result):
        """Sends a request body; returns a Response for an ok response (whose result is
        decode_result applied to a Decoder) or raises CoopError for an error response."""
        d = Decoder(self.exchange(body))
        status = d.u8()
        diagnostics = d.list(decode_diagnostic)
        if status == 0:
            result = decode_result(d)
            d.finish()
            return Response(diagnostics, result)
        if status == 1:
            code = ErrorCode(d.u8())
            message = d.string()
            d.finish()
            raise CoopError(code, message, diagnostics)
        raise DecodeError(f"invalid status {status}")

    def info(self):
        def decode(d):
            return {
                "protocol_version": d.u32(),
                "coop_version": d.string(),
                "llvm_version": d.string(),
                "process_triple": d.string(),
                "default_target_triple": d.string(),
                "host_cpu": d.string(),
                "host_features": d.list(Decoder.string),
            }
        return self.request(Encoder().u8(RequestKind.INFO).build(), decode).result

    def list_targets(self):
        body = Encoder().u8(RequestKind.LIST_TARGETS).build()
        return self.request(body, lambda d: d.list(decode_target)).result

    def describe_target(self, triple=None, cpu="", features=""):
        body = encode_target_spec(Encoder().u8(RequestKind.DESCRIBE_TARGET), triple, cpu, features)
        return self.request(body.build(), decode_target_description).result

    def optimize(self, modules, **kwargs):
        """Sends an Optimize request (see optimize_body) and returns its Response, whose result is
        the module: bytes for bitcode, str for textual IR."""
        text = kwargs.get("output_format", OutputFormat.TEXT) == OutputFormat.TEXT
        response = self.request(optimize_body(modules, **kwargs), Decoder.bytes)
        if text:
            response.result = response.result.decode("utf-8", errors="replace")
        return response

    def compile(self, modules, **kwargs):
        """Sends a Compile request (see compile_body) and returns its Response, whose result is
        the output: bytes for an object file, str for assembly. The Response's final_module is
        the final module, if the request asked for it (bytes for bitcode, str for textual IR),
        or else None."""
        assembly = kwargs.get("output_kind", OutputKind.OBJECT) == OutputKind.ASSEMBLY
        final_text = kwargs.get("final_module") == OutputFormat.TEXT
        response = self.request(compile_body(modules, **kwargs),
                                lambda d: (d.bytes(), d.option(Decoder.bytes)))
        response.result, response.final_module = response.result
        if assembly:
            response.result = response.result.decode("utf-8", errors="replace")
        if final_text and response.final_module is not None:
            response.final_module = response.final_module.decode("utf-8", errors="replace")
        return response

    # Lifecycle.

    def close_stdin(self):
        try:
            self.proc.stdin.close()
        except BrokenPipeError:
            pass

    def wait(self, timeout=60):
        if self.returncode is None:
            self.close_stdin()
            self.returncode = self.proc.wait(timeout)
            self.proc.stdout.close()
        return self.returncode

    def close(self):
        """Closes stdin and returns the exit status."""
        return self.wait()

    def kill(self):
        if self.proc.poll() is None:
            self.proc.kill()
        return self.wait()

    def stderr(self):
        self._stderr.seek(0)
        return self._stderr.read().decode("utf-8", errors="replace")

    def dispose(self):
        """Kills the process if it's still running and releases everything it holds."""
        self.kill()
        self._stderr.close()
