#include "wire.h"

#include "llvm/Support/Endian.h"
#include "llvm/Support/Errc.h"
#include "llvm/Support/FormatVariadic.h"

#include <algorithm>
#include <cerrno>
#include <cstring>

#include <unistd.h>

using namespace llvm;

namespace coop::wire {

//=== Frame I/O ====================================================================================

namespace {

// Reads up to N bytes (fewer only at EOF), retrying on EINTR. Returns how many it read.
Expected<size_t> readFully(int Fd, char *Buffer, size_t N) {
  size_t Done = 0;
  while (Done < N) {
    ssize_t Got = ::read(Fd, Buffer + Done, N - Done);
    if (Got == 0)
      break;
    if (Got < 0) {
      if (errno == EINTR)
        continue;
      return errorCodeToError(std::error_code(errno, std::generic_category()));
    }
    Done += static_cast<size_t>(Got);
  }
  return Done;
}

Error writeFully(int Fd, StringRef Data) {
  while (!Data.empty()) {
    ssize_t Put = ::write(Fd, Data.data(), Data.size());
    if (Put < 0) {
      if (errno == EINTR)
        continue;
      return errorCodeToError(std::error_code(errno, std::generic_category()));
    }
    Data = Data.drop_front(static_cast<size_t>(Put));
  }
  return Error::success();
}

} // namespace

Expected<bool> readFrame(int Fd, SmallVectorImpl<char> &Body) {
  Body.clear();

  char Header[4];
  Expected<size_t> Got = readFully(Fd, Header, sizeof Header);
  if (!Got)
    return createFileError("stdin", Got.takeError());
  if (*Got == 0)
    return false;
  if (*Got < sizeof Header)
    return createStringError(errc::io_error,
                             formatv("EOF in the length of a frame (after {0} of 4 bytes)", *Got));
  uint32_t Length = support::endian::read32le(Header);

  // Grow the buffer geometrically, starting from a size that covers most requests.
  constexpr size_t InitialChunk = size_t(1) << 20;
  size_t Have = 0;
  while (Have < Length) {
    size_t Want = std::min<size_t>(Length, std::max(InitialChunk, 2 * Have));
    Body.resize_for_overwrite(Want);
    Got = readFully(Fd, Body.data() + Have, Want - Have);
    if (!Got)
      return createFileError("stdin", Got.takeError());
    Have += *Got;
    if (Have < Want)
      return createStringError(errc::io_error,
                               formatv("EOF in the body of a frame (after {0} of {1} bytes)",
                                       Have, Length));
  }
  return true;
}

Error writeFrame(int Fd, ArrayRef<StringRef> Pieces) {
  uint64_t Length = 0;
  for (StringRef Piece : Pieces)
    Length += Piece.size();
  if (Length > MaxFrameLength)
    return createStringError(errc::invalid_argument, "frame body too large (%llu bytes)",
                             static_cast<unsigned long long>(Length));
  char Header[4];
  support::endian::write32le(Header, static_cast<uint32_t>(Length));
  if (Error E = writeFully(Fd, StringRef(Header, sizeof Header)))
    return createFileError("stdout", std::move(E));
  for (StringRef Piece : Pieces)
    if (Error E = writeFully(Fd, Piece))
      return createFileError("stdout", std::move(E));
  return Error::success();
}

//=== Reader =======================================================================================

const char *Reader::take(size_t N, StringRef What) {
  if (Failure)
    return nullptr;
  if (N > remaining()) {
    fail(formatv("{0} needs {1} bytes, but only {2} remain", What, N, remaining()));
    return nullptr;
  }
  const char *P = Data.data() + Offset;
  Offset += N;
  return P;
}

uint8_t Reader::u8() {
  const char *P = take(1, "u8");
  return P ? static_cast<uint8_t>(*P) : 0;
}

uint32_t Reader::u32() {
  const char *P = take(4, "u32");
  return P ? support::endian::read32le(P) : 0;
}

int32_t Reader::i32() { return static_cast<int32_t>(u32()); }

uint64_t Reader::u64() {
  const char *P = take(8, "u64");
  return P ? support::endian::read64le(P) : 0;
}

bool Reader::boolean() {
  size_t Start = Offset;
  uint8_t V = u8();
  if (V > 1) {
    Offset = Start;
    fail(formatv("invalid bool {0}", V));
    return false;
  }
  return V == 1;
}

StringRef Reader::bytes() {
  uint32_t Length = u32();
  const char *P = take(Length, "the contents of bytes");
  return P ? StringRef(P, Length) : StringRef();
}

bool Reader::optionTag() {
  size_t Start = Offset;
  uint8_t Tag = u8();
  if (Tag > 1) {
    Offset = Start;
    fail(formatv("invalid option tag {0}", Tag));
    return false;
  }
  return Tag == 1;
}

uint32_t Reader::listCount(size_t MinElementSize) {
  size_t Start = Offset;
  uint32_t Count = u32();
  if (Failure)
    return 0;
  if (MinElementSize != 0 && Count > remaining() / MinElementSize) {
    Offset = Start;
    fail(formatv("a list of {0} elements can't fit in the remaining {1} bytes", Count,
                 remaining()));
    return 0;
  }
  return Count;
}

uint8_t Reader::enumValue(uint8_t Max, bool ZeroIsValid, StringRef What) {
  size_t Start = Offset;
  uint8_t V = u8();
  if (Failure)
    return 0;
  if (V > Max || (V == 0 && !ZeroIsValid)) {
    Offset = Start;
    fail(formatv("invalid {0} {1}", What, V));
    return 0;
  }
  return V;
}

void Reader::fail(const Twine &Message) {
  if (!Failure)
    Failure = formatv("at offset {0}: {1}", Offset, Message.str()).str();
}

Error Reader::finish() {
  if (!Failure && remaining() != 0)
    fail(formatv("{0} bytes left over", remaining()));
  if (Failure)
    return createStringError(errc::invalid_argument, *Failure);
  return Error::success();
}

//=== Writer =======================================================================================

void Writer::u32(uint32_t V) {
  char Buffer[4];
  support::endian::write32le(Buffer, V);
  Out.append(Buffer, Buffer + sizeof Buffer);
}

void Writer::u64(uint64_t V) {
  char Buffer[8];
  support::endian::write64le(Buffer, V);
  Out.append(Buffer, Buffer + sizeof Buffer);
}

void Writer::lengthOrCount(size_t N) {
  if (N > UINT32_MAX) {
    Failed = true;
    u32(0);
    return;
  }
  u32(static_cast<uint32_t>(N));
}

void Writer::bytes(StringRef V) {
  lengthOrCount(V.size());
  if (!Failed)
    Out.append(V.begin(), V.end());
}

void Writer::listCount(size_t Count) { lengthOrCount(Count); }

} // namespace coop::wire
