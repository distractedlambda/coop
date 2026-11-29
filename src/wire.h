// The lowest layer of the protocol (docs/protocol.md): reading and writing frames on raw file
// descriptors, and a bounds-checked reader and a writer for the primitive encodings.

#ifndef COOP_WIRE_H
#define COOP_WIRE_H

#include "llvm/ADT/SmallVector.h"
#include "llvm/ADT/StringRef.h"
#include "llvm/Support/Endian.h"
#include "llvm/Support/Error.h"
#include "llvm/Support/raw_ostream.h"

#include <cstddef>
#include <cstdint>
#include <optional>
#include <string>

namespace coop::wire {

/// The largest body a frame can have.
constexpr uint64_t MaxFrameLength = UINT32_MAX;

/// Reads one frame from \p Fd into \p Body (replacing its contents). Returns false if \p Fd is at
/// EOF before the first byte of the frame, and an error if it reaches EOF in the middle of the
/// frame or a read fails. Memory for the body grows as its bytes arrive, so a bogus length
/// doesn't cause a huge allocation by itself.
llvm::Expected<bool> readFrame(int Fd, llvm::SmallVectorImpl<char> &Body);

/// Writes one frame to \p Fd whose body is the concatenation of \p Pieces.
llvm::Error writeFrame(int Fd, llvm::ArrayRef<llvm::StringRef> Pieces);

/// Decodes primitives from a frame body, checking bounds. The first failure is remembered, and
/// every read after it returns a zero value without consuming anything, so a decoder can read a
/// whole message and check for failure once, with finish(). A list count that can't possibly fit
/// in the remaining bytes counts as a failure, which makes it safe to reserve space for a list's
/// elements by its count.
class Reader {
public:
  explicit Reader(llvm::StringRef Data) : Data(Data) {}

  uint8_t u8();
  uint32_t u32();
  int32_t i32();
  uint64_t u64();
  bool boolean();
  /// The bytes are a view into the reader's data.
  llvm::StringRef bytes();
  llvm::StringRef string() { return bytes(); }
  /// Reads an option<T>'s tag; true means a T follows.
  bool optionTag();
  /// Reads an option<bool>.
  std::optional<bool> optionalBoolean() {
    if (optionTag())
      return boolean();
    return std::nullopt;
  }
  /// Reads a list<T>'s count, where every T takes at least \p MinElementSize bytes.
  uint32_t listCount(size_t MinElementSize = 1);
  /// Reads an enum, whose valid values are 0 to \p Max (inclusive) or 1 to \p Max (if
  /// \p ZeroIsValid is false).
  uint8_t enumValue(uint8_t Max, bool ZeroIsValid, llvm::StringRef What);

  /// Records a failure (if there was none yet) at the current offset, e.g. for a value that's
  /// well-formed but invalid; \p Message describes it.
  void fail(const llvm::Twine &Message);

  bool failed() const { return Failure.has_value(); }
  size_t offset() const { return Offset; }
  size_t remaining() const { return Data.size() - Offset; }

  /// Returns the first failure, if any, or else a failure if there are bytes left over. The error
  /// is a string error describing the problem and where it is.
  llvm::Error finish();

private:
  /// Consumes \p N bytes and returns a pointer to them, or records a failure and returns null.
  const char *take(size_t N, llvm::StringRef What);

  llvm::StringRef Data;
  size_t Offset = 0;
  std::optional<std::string> Failure;
};

/// Encodes primitives by appending them to a buffer. Lengths and counts that don't fit in a u32
/// make the writer fail; failed() then says so, and the buffer's contents are meaningless.
class Writer {
public:
  explicit Writer(llvm::SmallVectorImpl<char> &Out) : Out(Out) {}

  void u8(uint8_t V) { Out.push_back(static_cast<char>(V)); }
  void u32(uint32_t V);
  void i32(int32_t V) { u32(static_cast<uint32_t>(V)); }
  void u64(uint64_t V);
  void boolean(bool V) { u8(V ? 1 : 0); }
  void bytes(llvm::StringRef V);
  /// Writes bytes whose contents \p Write writes to the raw_ostream it gets, straight into the
  /// buffer (rather than into a copy first).
  template <typename Fn> void bytesWith(Fn Write);
  void string(llvm::StringRef V) { bytes(V); }
  void optionTag(bool Present) { u8(Present ? 1 : 0); }
  void listCount(size_t Count);

  bool failed() const { return Failed; }

private:
  void lengthOrCount(size_t N);

  llvm::SmallVectorImpl<char> &Out;
  bool Failed = false;
};

template <typename Fn> void Writer::bytesWith(Fn Write) {
  size_t Start = Out.size();
  u32(0);
  {
    llvm::raw_svector_ostream OS(Out);
    Write(static_cast<llvm::raw_ostream &>(OS));
  }
  size_t Length = Out.size() - Start - 4;
  if (Length > UINT32_MAX) {
    Failed = true;
    return;
  }
  llvm::support::endian::write32le(Out.data() + Start, static_cast<uint32_t>(Length));
}

} // namespace coop::wire

#endif // COOP_WIRE_H
