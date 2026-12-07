#lang rhombus/scribble/manual

@(import:
    meta_label:
      rhombus/and_meta open
      rhombus/thread open
      coop
      coop open)

@title{COOP: Codegen Out Of Process}

@docmodule(coop)

COOP is a single executable, @tt{coop}, that statically
links LLVM 23 and that a compiler runs as a subprocess to
optimize LLVM IR, to compile it to object files or assembly,
and to answer questions about targets. A @tt{coop} process
reads requests from its standard input and writes one
response to each of them to its standard output, in a small
binary protocol; it keeps nothing from one request to the
next, so a client can send any request to any @tt{coop}
process (of the same version), and can start or replace
processes as it sees fit. Parallelism comes from running
several processes.

The @rhombusmodname(coop) library manages @tt{coop}
processes, and offers one blocking method per kind of
request, which encodes the request, waits for the response,
and decodes it into Rhombus values (or throws an exception
for an error response). The protocol itself is specified by
@tt{docs/protocol.md} in COOP's repository; this document
describes the protocol's requests only as far as the
library's interface requires, and defers to the
specification for the details of how @tt{coop} carries them
out.

COOP's releases include @tt{coop} executables for x86-64
and AArch64 Linux and for AArch64 macOS, which the package
catalog serves as one package per platform (e.g.,
@tt{coop-aarch64-macosx}); @tt{coop-lib} depends on the one
for the current platform, so installing the library installs
the executable that matches it. The hardened executables
(see @rhombus(coop.Process)) are larger, and optional: the
@tt{coop-hardened} package installs the one for the current
platform. On other platforms, or to use another build of
@tt{coop}, the @tt{COOP} environment variable (or
@rhombus(~executable)) names the executable.

@margin_note{COOP is a work-in-progress; until its first
release, the protocol (and with it this library) may change
in incompatible ways.}

@//=============================================================================
@section{Processes}

@doc(
  class coop.Process():
    implements Closeable
    constructor (
      ~executable: executable :: maybe(PathString) = #false,
      ~hardened: hardened :: Any.to_boolean = #false,
      ~args: args :: List.of(StringNoNull) = [],
      ~stderr: echo :: maybe(Port.Output) = #false,
    )
){
  A handle on a @tt{coop} subprocess, which starts the
  subprocess when it is constructed and again, on demand,
  after the subprocess has died.

  The executable is @rhombus(executable) if it is given;
  otherwise, it is the value of the @tt{COOP} environment
  variable if that is set, or else the one that the
  @tt{coop-}@italic{platform} package for the current
  platform holds (e.g., @tt{coop-x86_64-linux}), if that is
  installed, or else the first @tt{coop} on the @tt{PATH}.
  If @rhombus(hardened) is true, the executable is instead
  the value of @tt{COOP_HARDENED}, or else the one in the
  @tt{coop-hardened-}@italic{platform} package (which the
  @tt{coop-hardened} package installs), or else the first
  @tt{coop-hardened} on the @tt{PATH}; that is, the variant
  of @tt{coop} built with LLVM's assertions and with
  trapping checks for undefined behavior, which is slower
  but turns many of LLVM's bugs (and many problems with its
  input that LLVM doesn't diagnose) into crashes with a
  message, rather than into miscompilations. It is an
  error to give both @rhombus(executable) and a true
  @rhombus(hardened). A pathless @rhombus(executable) (or
  environment variable) is looked up on the @tt{PATH}, and a
  relative path is made absolute when the
  @rhombus(coop.Process) is constructed, so that a change of
  directory doesn't affect later restarts.

  The @rhombus(args) are the subprocess's command-line
  arguments, which @tt{coop} hands to LLVM's command-line
  option parser; they set LLVM's process-wide options (e.g.,
  @rhombus("-x86-asm-syntax=intel") or
  @rhombus("-pass-remarks=inline")), which then apply to
  every request. @tt{coop -help} lists them.

  The subprocess runs in a fresh process group, under a
  fresh @rhombus(Custodian) that kills it when shut down,
  and whose parent is the custodian that was current when
  the @rhombus(coop.Process) was constructed; the same goes
  for every subprocess that a later request starts,
  whichever thread (and so whichever current custodian) the
  request comes from. Once that custodian is shut down, the
  subprocess is gone, and requests throw
  @rhombus(coop.Failure, ~class). A thread continuously
  reads the subprocess's standard error (which LLVM writes
  messages and crash reports to), so that @tt{coop} can't
  block on a full pipe, and keeps its last 64 KiB for
  reporting crashes; if @rhombus(echo) is a port, the thread
  also copies everything it reads to @rhombus(echo).

  Before the constructor returns, it sends a
  @rhombus(coop.Process.info) request to the new subprocess
  and checks that the subprocess speaks
  @rhombus(coop.protocol_version); if it doesn't, the
  constructor kills the subprocess and throws
  @rhombus(coop.Failure, ~class). Restarts check the same
  way.

  A @rhombus(coop.Process) is safe to use from several
  threads, but it sends one request at a time, as the
  protocol requires; a request that arrives while another is
  in flight waits for it to finish. More
  @rhombus(coop.Process)es are the way to run requests in
  parallel.
}

@doc(
  property (proc :: coop.Process).executable :: Path
  property (proc :: coop.Process).args :: List.of(String)
  property (proc :: coop.Process).pid :: maybe(Nat)
){
  The executable and command-line arguments that
  @rhombus(proc) runs (the former as an absolute path), and
  the operating system's process ID of its current
  subprocess, or @rhombus(#false) if it has none at the
  moment (because the last one died or was killed, or
  because @rhombus(proc) was closed).
}

@doc(
  method (proc :: coop.Process).close() :: Void
){
  Closes the standard input of @rhombus(proc)'s subprocess,
  which makes @tt{coop} exit, and waits for it to do so;
  then shuts down the subprocess's custodian. If a request
  is in flight in another thread,
  @rhombus(coop.Process.close) waits for it to finish first.

  Once closed, @rhombus(proc) stays closed: a later request
  throws @rhombus(coop.Failure, ~class) instead of starting
  a new subprocess. Closing a closed @rhombus(proc) has no
  effect. Since @rhombus(coop.Process) implements
  @rhombus(Closeable, ~class), @rhombus(Closeable.let) can
  close one at the end of a block.
}

@doc(
  method (proc :: coop.Process).kill() :: Void
){
  Kills @rhombus(proc)'s current subprocess, if it has one,
  without closing @rhombus(proc). If a request is in flight
  in another thread, that request throws
  @rhombus(coop.Crash, ~class), as it would for any other
  death of the subprocess; this makes
  @rhombus(coop.Process.kill) a way to cancel a long-running
  request. Either way, the next request starts a new
  subprocess.
}

@//=============================================================================
@section{Requests}

Each request method of @rhombus(coop.Process) starts a
subprocess first if @rhombus(proc) has none (after a crash
or a @rhombus(coop.Process.kill)), sends its request, and
waits for the response. An error response throws
@rhombus(coop.ErrorResponse, ~class); the death of the
subprocess while it carries out a request throws
@rhombus(coop.Crash, ~class), and leaves @rhombus(proc) to
start a new subprocess for the next request (which is safe,
because @tt{coop} keeps no state between requests).

@doc(
  method (proc :: coop.Process).info() :: coop.Info
){
  Describes @rhombus(proc)'s subprocess and the machine it
  runs on.
}

@doc(
  method (proc :: coop.Process).targets() :: List.of(coop.Target)
){
  Lists the targets that @rhombus(proc)'s @tt{coop} has,
  sorted by name.
}

@doc(
  method (proc :: coop.Process).describe_target(
    ~triple: triple :: maybe(String) = #false,
    ~cpu: cpu :: String = "",
    ~features: features :: String || List.of(String) = "",
  ) :: coop.TargetDescription
){
  Describes the target that a @deftech{target spec} picks;
  that is, a @rhombus(triple), a @rhombus(cpu), and
  @rhombus(features), which @rhombus(coop.Process.optimize)
  and @rhombus(coop.Process.compile) take as well.

  The @rhombus(triple) is normalized the way LLVM normalizes
  triples (e.g., @rhombus("x86_64-linux-gnu") becomes
  @rhombus("x86_64-unknown-linux-gnu")), and it defaults to
  @rhombus(coop.Info.default_target_triple) here (and to the
  triple of the request's module for the other requests).

  The @rhombus(cpu) is one of the target's CPU names (as
  @rhombus(coop.TargetDescription.cpus) lists them) or an
  alias that the target accepts for one; an empty
  @rhombus(cpu) leaves the choice to the target, which is
  not always the same as its @rhombus("generic") CPU; and
  @rhombus("native") means the CPU of the machine @tt{coop}
  runs on, together with its features, which is only valid
  for a @rhombus(triple) of that machine's architecture.

  The @rhombus(features) are items that each enable (with a
  @litchar{+} prefix) or disable (with @litchar{-}) one of
  the target's features, as a comma-separated string (e.g.,
  @rhombus("+avx2,-fma")) or as a list of strings (e.g.,
  @rhombus(["+avx2", "-fma"])); later items override earlier
  ones.

  An unknown @rhombus(triple) is @rhombus(#'unknown_target),
  and a @rhombus(cpu) or a feature that the target doesn't
  have is @rhombus(#'invalid_target_spec), rather than the
  warning that LLVM itself prints for them.
}

@doc(
  method (proc :: coop.Process).optimize(
    modules :: Bytes || String || List.of(Bytes || String),
    ~link_only_needed: link_only_needed :: Any.to_boolean = #false,
    ~triple: triple :: maybe(String) = #false,
    ~cpu: cpu :: String = "",
    ~features: features :: String || List.of(String) = "",
    ~pipeline: pipeline :: String = "",
    ~preserve: preserve :: maybe(List.of(String || Bytes)) = #false,
    ~loop_interleaving:
      loop_interleaving :: Boolean || matching(#'default) = #'default,
    ~loop_unrolling:
      loop_unrolling :: Boolean || matching(#'default) = #'default,
    ~merge_functions:
      merge_functions :: Boolean || matching(#'default) = #'default,
    ~inliner_threshold:
      inliner_threshold :: maybe(Int.in(-1, 1_000_000)) = #false,
    ~output: output :: Any.of(#'bitcode, #'text) = #'bitcode,
  ) :: coop.Optimized
){
  Runs an LLVM optimization @rhombus(pipeline) over
  @rhombus(modules), and returns the resulting module as
  bitcode (a byte string) or as textual IR (a string), as
  @rhombus(output) selects.

  The @rhombus(modules) are one module or a nonempty list of
  them, each as LLVM bitcode (a byte string) or as textual
  IR (a string, which is mostly useful for tests and
  debugging). The first module is the @deftech{primary
  module}, and the rest are linked into it, in order, by
  LLVM's IR linker; if @rhombus(link_only_needed) is true, a
  later module contributes only the definitions that are
  needed to resolve references that are still undefined at
  that point (as for a library), and otherwise it
  contributes all of its definitions. Every module is
  checked by LLVM's IR verifier before linking.

  The target is the one that the @tech{target spec} of
  @rhombus(triple), @rhombus(cpu), and @rhombus(features)
  picks, with the @tech{primary module}'s triple as the
  default @rhombus(triple); the linked module gets the
  target's triple and data layout if it has none, and must
  agree with the target if it has them. If none of
  @rhombus(triple), @rhombus(cpu), or @rhombus(features) is
  given (or all of them are empty), the request has no
  target spec, and the module's own triple (if any) chooses
  the target; a module without a triple is then optimized
  without a target, with LLVM's target-independent defaults
  (e.g., for cost models).

  The @rhombus(pipeline) uses the textual syntax of LLVM's
  new pass manager, as @tt{opt -passes=} takes it: e.g.,
  @rhombus("default<O2>"), @rhombus("lto<O3>"), or
  @rhombus("function(instcombine),globaldce"). An empty
  @rhombus(pipeline) runs no passes, which makes
  @rhombus(coop.Process.optimize) a way to link and verify
  modules, or to convert between bitcode and textual IR.

  If @rhombus(preserve) is a list, every function and global
  variable (and alias and ifunc) that the module defines
  with external linkage is first made internal, except those
  that @rhombus(preserve) names (by their IR names); the
  @rhombus(pipeline) can then delete what nothing uses any
  more. A name that the module doesn't define gets a warning
  diagnostic.

  The remaining options are LLVM's pipeline tuning options,
  which @rhombus("default<...>") and the other preset
  pipelines consult; @rhombus(#'default) (or
  @rhombus(#false), for @rhombus(inliner_threshold)) leaves
  an option at LLVM's default, which LLVM's command-line
  options can change (see @rhombus(coop.Process)'s
  @rhombus(args)). An @rhombus(inliner_threshold) of
  @rhombus(-1) also means the default for the pipeline's
  optimization level. Loop and SLP vectorization are not
  options: the preset pipelines enable both at @tt{O2} and
  @tt{O3}, and a @rhombus(pipeline) can control them only by
  naming their passes itself.

  The resulting @rhombus(coop.Optimized) carries the
  diagnostics that LLVM reported along the way (warnings,
  and optimization remarks if @rhombus(args) enables them).
  A @rhombus(pipeline) that doesn't parse is
  @rhombus(#'invalid_pipeline); other errors are described
  in @rhombus(coop.ErrorCode, ~annot). The optimization
  levels @tt{Os} and @tt{Oz}, which LLVM 23 no longer has
  (size optimization comes from the @tt{optsize} and
  @tt{minsize} function attributes instead), are an
  exception: LLVM reports either one as a pass parameter
  (e.g., in @rhombus("default<Oz>")) as a fatal error,
  which crashes @tt{coop}, and so throws
  @rhombus(coop.Crash, ~class).
}

@doc(
  method (proc :: coop.Process).compile(
    modules :: Bytes || String || List.of(Bytes || String),
    ~link_only_needed: link_only_needed :: Any.to_boolean = #false,
    ~triple: triple :: maybe(String) = #false,
    ~cpu: cpu :: String = "",
    ~features: features :: String || List.of(String) = "",
    ~pipeline: pipeline :: maybe(String) = #false,
    ~preserve: preserve :: maybe(List.of(String || Bytes)) = #false,
    ~loop_interleaving:
      loop_interleaving :: Boolean || matching(#'default) = #'default,
    ~loop_unrolling:
      loop_unrolling :: Boolean || matching(#'default) = #'default,
    ~merge_functions:
      merge_functions :: Boolean || matching(#'default) = #'default,
    ~inliner_threshold:
      inliner_threshold :: maybe(Int.in(-1, 1_000_000)) = #false,
    ~output: output :: Any.of(#'object, #'assembly) = #'object,
    ~opt_level: opt_level :: coop.OptLevel = #'default,
    ~reloc_model: reloc_model :: maybe(coop.RelocModel) = #false,
    ~code_model: code_model :: maybe(coop.CodeModel) = #false,
    ~function_sections:
      function_sections :: Boolean || matching(#'default) = #'default,
    ~data_sections:
      data_sections :: Boolean || matching(#'default) = #'default,
    ~final_module: final_module :: maybe(Any.of(#'bitcode, #'text)) = #false,
  ) :: coop.Compiled
){
  Compiles @rhombus(modules) to an object file (a byte
  string) or to assembly (a string), as @rhombus(output)
  selects, optionally running an optimization pipeline over
  them first, and optionally returning the module as code
  generation left it.

  The @rhombus(modules) are loaded and linked as for
  @rhombus(coop.Process.optimize), and the target is the one
  that the @tech{target spec} of @rhombus(triple),
  @rhombus(cpu), and @rhombus(features) picks, with the
  @tech{primary module}'s triple as the default
  @rhombus(triple); unlike @rhombus(coop.Process.optimize),
  @rhombus(coop.Process.compile) always needs a target, so a
  module without a triple needs a @rhombus(triple).

  If any of @rhombus(pipeline), @rhombus(preserve), and the
  tuning options is given, the request includes an
  optimization step, which works exactly as
  @rhombus(coop.Process.optimize) does (with an empty
  @rhombus(pipeline) if only @rhombus(preserve) or tuning
  options are given), and with the same target configuration
  as code generation; this saves sending a module back and
  forth when a compiler wants it both optimized and
  compiled.

  The code generator then works as follows:

  @itemlist(
    @item{@rhombus(opt_level) is the code generator's
    optimization level (as in @tt{llc}'s @tt{-O0} to
    @tt{-O3}), which is independent of the
    @rhombus(pipeline)'s;},

    @item{@rhombus(reloc_model) and @rhombus(code_model) are
    the relocation and code models, where @rhombus(#false)
    leaves the choice to the module (its @tt{"PIC Level"}
    and @tt{"Code Model"} module flags, as LLVM's LTO does)
    or else to the target; most models that a target
    doesn't support are fatal errors (see below), but those
    that LLVM would compile anyway (e.g., the large code
    model for 32-bit x86) are @rhombus(#'unsupported); and},

    @item{@rhombus(function_sections) and
    @rhombus(data_sections) put every function and every
    global variable in a section of its own, so that a
    linker can drop the unused ones; @rhombus(#'default)
    leaves them off, except for data sections on targets
    that default to them (Wasm and XCOFF).})

  Assembly is in the target's syntax, with comments (as
  clang's @tt{-S} output has them), and LLVM's command-line
  options that change it apply (see @rhombus(coop.Process)'s
  @rhombus(args)). A target that can't emit the requested
  @rhombus(output) is @rhombus(#'unsupported); in LLVM 23,
  NVPTX and XCore emit only assembly. So is a module with
  thread-local variables (that remain after the
  optimization step) for a target whose thread-local
  storage LLVM would get wrong, e.g.
  @tt{thumbv7m-apple-macho} (Mach-O, but not for Darwin);
  @tt{docs/protocol.md} lists them (as of LLVM 23).

  If @rhombus(final_module) isn't @rhombus(#false), the
  result's @rhombus(coop.Compiled.final_module) is the
  module as it was once the code generator was done with it,
  as bitcode (a byte string) or as textual IR (a string), as
  @rhombus(final_module) selects. Code generation changes
  the IR before it selects instructions, so this is neither
  the module of @rhombus(modules) nor the one that the
  optimization step made; e.g., LLVM's IR passes for code
  generation expand atomic operations that the target
  lacks, lower intrinsics such as @tt{llvm.memcpy} and the
  stack protector, and move instructions closer to their
  uses, all depending on @rhombus(opt_level) and the target.
  The final module isn't verified (although it has been
  valid IR in every case tried), and compiling it again
  needn't give the same output.

  Errors that the code generator reports as error
  diagnostics (e.g., an inline-assembly constraint that no
  register satisfies) are @rhombus(#'codegen_failure), with
  the details in the diagnostics. LLVM reports a few
  problems with a module as fatal errors, however, which
  crash @tt{coop}, and so throw
  @rhombus(coop.Crash, ~class); most notably, IR that the
  target's instruction selection can't handle (@tt{LLVM
  ERROR: Cannot select: ...}). So do some target specs,
  ABIs, and relocation and code models that LLVM reliably
  reports as fatal errors, which @tt{coop} leaves to LLVM
  (rather than checking for them itself, as it does for
  those that LLVM would get wrong quietly); e.g., a RISC-V
  CPU and features that don't make a valid ISA for the
  triple, or the tiny code model for x86-64.
  @tt{docs/protocol.md} lists the ones that are known (as
  of LLVM 23).
}

@//=============================================================================
@section{Results}

@doc(
  class coop.Info(
    protocol_version :: Nat,
    coop_version :: String,
    llvm_version :: String,
    process_triple :: String,
    default_target_triple :: String,
    host_cpu :: String,
    host_features :: List.of(String),
  )
){
  The result of @rhombus(coop.Process.info): the protocol
  version that @tt{coop} speaks, the versions of @tt{coop}
  and of the LLVM it links, the triple that @tt{coop} itself
  was built for, LLVM's default target triple (which can
  differ from the former; e.g., a Linux @tt{coop} built
  against musl has a @tt{-musl} process triple but a
  @tt{-gnu} default target triple), and LLVM's name for the
  host's CPU along with the host's features (each prefixed
  with @litchar{+} or @litchar{-}, sorted by name, and
  possibly empty on hosts where LLVM can't detect features).
}

@doc(
  class coop.Target(
    name :: String,
    description :: String,
    has_target_machine :: Boolean,
  )
){
  An element of the result of
  @rhombus(coop.Process.targets): a target's name in LLVM
  (e.g., @rhombus("x86-64") or @rhombus("aarch64")), its
  description, and whether it can generate code (which all
  of LLVM's targets can). A target's name is neither a
  triple nor necessarily an architecture's name, and
  requests pick targets by triple instead.
}

@doc(
  class coop.TargetDescription(
    triple :: String,
    target_name :: String,
    object_format :: coop.ObjectFormat,
    data_layout :: String,
    pointer_size :: Nat,
    little_endian :: Boolean,
    cpu :: String,
    enabled_features :: List.of(String),
    cpus :: List.of(String),
    features :: List.of(coop.Feature),
  )
  class coop.Feature(name :: String, description :: String)
){
  The result of @rhombus(coop.Process.describe_target): the
  normalized triple; the target's name (as
  @rhombus(coop.Target.name)); the object format that the
  triple implies; the target's data layout string for the
  triple, which is what a compiler should put in the modules
  it generates for that triple (and from which the sizes and
  alignments of types follow); the size of a pointer in
  address space 0, in bits; whether the target is
  little-endian; the CPU that the target settled on (the
  spec's or, for @rhombus("native"), the host's, or the CPU
  that either one stands for if it is an alias; or, for an
  empty CPU, whatever name the target gives its default,
  which can itself be empty); the names of the features that
  are on, sorted (including those that only describe the
  triple or tune scheduling); and the names of all of the
  target's CPUs (not aliases) and all of its features, both
  sorted.
}

@doc(
  class coop.Optimized(
    module :: Bytes || String,
    diagnostics :: List.of(coop.Diagnostic),
  )
  class coop.Compiled(
    output :: Bytes || String,
    final_module :: maybe(Bytes || String),
    diagnostics :: List.of(coop.Diagnostic),
  )
){
  The results of @rhombus(coop.Process.optimize) and
  @rhombus(coop.Process.compile): a module (as bitcode in a
  byte string, or as textual IR in a string) or an object
  file (in a byte string) or assembly (in a string), the
  latter with the final module if the request asked for it
  (and @rhombus(#false) otherwise), along with the
  diagnostics that LLVM reported while carrying out the
  request, in the order that it reported them.

  Strings that come from @tt{coop} are decoded from UTF-8
  leniently, with @rhombus(Char"\uFFFD") in place of invalid
  sequences, since some of them (such as symbol names in
  assembly) can contain arbitrary bytes from a module.
}

@doc(
  class coop.Diagnostic(severity :: coop.Severity, message :: String)
){
  A message that LLVM reported while carrying out a request,
  such as a warning from the IR linker or the code
  generator, or an optimization remark that the subprocess's
  command line enabled. Error responses carry diagnostics
  too (see @rhombus(coop.ErrorResponse, ~class));
  @rhombus(coop.Process.info),
  @rhombus(coop.Process.targets), and
  @rhombus(coop.Process.describe_target) discard theirs,
  which in practice they never have.
}

@//=============================================================================
@section{Enumerations}

@doc(
  enum coop.Severity
  | error
  | warning
  | remark
  | note
){
  The severity of a @rhombus(coop.Diagnostic).
}

@doc(
  enum coop.ObjectFormat
  | unknown
  | coff
  | dxcontainer
  | elf
  | goff
  | macho
  | spirv
  | wasm
  | xcoff
){
  The object format of a target, as
  @rhombus(coop.TargetDescription.object_format) reports it.
}

@doc(
  enum coop.OptLevel
  | none
  | less
  | default
  | aggressive
  enum coop.RelocModel
  | static
  | pic
  | dynamic_no_pic
  | ropi
  | rwpi
  | ropi_rwpi
  enum coop.CodeModel
  | tiny
  | small
  | kernel
  | medium
  | large
){
  Options of @rhombus(coop.Process.compile): code-generation
  optimization levels (@tt{-O0} to @tt{-O3}), relocation
  models, and code models. The ROPI and RWPI relocation
  models (alone or together) exist only for ARM and Thumb
  ELF; most targets support only some code models, and
  @tt{docs/protocol.md} lists which ones (as of LLVM 23)
  and what happens for the others.
}

@doc(
  enum coop.ErrorCode
  | malformed_request
  | unknown_request_kind
  | response_too_large
  | invalid_module
  | link_failure
  | verification_failure
  | unknown_target
  | invalid_target_spec
  | target_mismatch
  | invalid_pipeline
  | codegen_failure
  | unsupported
  | optimization_failure
  | internal_error
){
  The kind of an error response, as
  @rhombus(coop.ErrorResponse.code) reports it:

  @itemlist(
    @item{@rhombus(#'malformed_request),
    @rhombus(#'unknown_request_kind), and
    @rhombus(#'internal_error) mean a bug in this library or
    in @tt{coop};},

    @item{@rhombus(#'response_too_large) means that a result
    wouldn't fit in a frame of the protocol (4 GiB);},

    @item{@rhombus(#'invalid_module) means that a module
    isn't valid bitcode or textual IR (including bitcode
    from a newer LLVM), @rhombus(#'verification_failure)
    that LLVM's IR verifier rejected a module (or, after an
    optimization pipeline, its result), and
    @rhombus(#'link_failure) that linking the modules failed
    (e.g., on conflicting definitions of a symbol);},

    @item{@rhombus(#'unknown_target) means that no target
    matches a triple, @rhombus(#'invalid_target_spec) that a
    @tech{target spec} names a CPU or a feature that the
    target lacks (or has no triple where it needs one), and
    @rhombus(#'target_mismatch) that a module's triple or
    data layout conflicts with the target's;},

    @item{@rhombus(#'invalid_pipeline) means that a pipeline
    doesn't parse, and @rhombus(#'optimization_failure) that
    a pass reported an error;},

    @item{@rhombus(#'codegen_failure) means that the code
    generator reported an error, and @rhombus(#'unsupported)
    that the target can't do what was asked (e.g., emit an
    object file, or use a particular code model).})
}

@//=============================================================================
@section{Exceptions}

@doc(
  class coop.Failure():
    extends Exn.Fail
){
  The kind of exception thrown for any failure of a request
  or of a @tt{coop} subprocess; in particular, for an
  executable that can't be found or run, for an executable
  that speaks another version of the protocol, for a request
  to a closed @rhombus(coop.Process) (or to one whose
  creating custodian has been shut down), and for a response
  that doesn't decode as the protocol specifies (which means
  a bug in this library or in @tt{coop}).
}

@doc(
  class coop.ErrorResponse(
    code :: coop.ErrorCode,
    response_message :: String,
    diagnostics :: List.of(coop.Diagnostic),
  ):
    extends coop.Failure
){
  The kind of exception thrown for an error response: the
  error's @rhombus(code), the message that @tt{coop} gave
  (which is meant for humans; its wording isn't part of the
  protocol), and the diagnostics that LLVM reported while
  carrying out the request, which often say more than the
  message does. The exception's own message combines
  @rhombus(code) and @rhombus(response_message).

  An error response leaves the subprocess as it was, ready
  for the next request.
}

@doc(
  class coop.Crash(exit_status :: Int, stderr :: String):
    extends coop.Failure
){
  The kind of exception thrown when a @tt{coop} subprocess
  dies while it carries out a request (or while it starts):
  the subprocess's exit status, and the end of what it wrote
  to its standard error (at most 64 KiB), where LLVM reports
  fatal errors and failed assertions, usually followed by a
  stack trace. The exception's own message includes the end
  of @rhombus(stderr), without the frames of stack traces.

  @tt{coop} exits with status 3 for LLVM's fatal usage
  errors and with status 4 for undefined behavior that a
  build with UBSan's runtime detects; any other death (e.g.,
  by a signal) is a crash of some other kind, such as a
  failed assertion or a fatal internal error in LLVM. Since
  @tt{coop} keeps no state between requests, the
  @rhombus(coop.Process) starts a new subprocess for its
  next request; a request that crashes @tt{coop} will
  usually crash it again, though, and a
  @rhombus(coop.Process) with @rhombus(~hardened) can turn
  some crashes (and some miscompilations) into assertion
  messages.
}

@doc(
  def coop.protocol_version :: Nat
){
  The version of the protocol that this library speaks,
  which a @tt{coop} executable must speak too.
}
