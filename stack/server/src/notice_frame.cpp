// A device screen's own notices (ADR 0036). See notice_frame.hpp.
//
// Ours, not copied.

#include <notice_frame.hpp>

#include <algorithm>
#include <cerrno>
#include <cmath>
#include <cstring>
#include <utility>
#include <vector>

#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>

namespace couchdogs {
namespace {

std::uint32_t u32(std::span<const std::uint8_t> data, std::size_t at) {
  return static_cast<std::uint32_t>(data[at]) | static_cast<std::uint32_t>(data[at + 1]) << 8 |
         static_cast<std::uint32_t>(data[at + 2]) << 16 | static_cast<std::uint32_t>(data[at + 3]) << 24;
}

std::int32_t i32(std::span<const std::uint8_t> data, std::size_t at) {
  return static_cast<std::int32_t>(u32(data, at));
}

bool side_ok(std::uint32_t value) { return value > 0 && value <= static_cast<std::uint32_t>(kNoticeMaxSide); }

} // namespace

std::optional<NoticeFrame> parse_notice_frame(std::span<const std::uint8_t> data) {
  if (data.size() < kNoticeHeaderSize) {
    return std::nullopt;
  }
  const bool v2 = std::memcmp(data.data(), kNoticeMagicV2, 8) == 0;
  if (!v2 && std::memcmp(data.data(), kNoticeMagic, 8) != 0) {
    return std::nullopt;
  }
  const auto root_w = u32(data, 8);
  const auto root_h = u32(data, 12);
  const auto x = i32(data, 16);
  const auto y = i32(data, 20);
  const auto w = u32(data, 24);
  const auto h = u32(data, 28);
  const auto stride = u32(data, 32);
  if (!side_ok(root_w) || !side_ok(root_h) || !side_ok(w) || !side_ok(h) || stride < w * 4 ||
      stride > static_cast<std::uint32_t>(kNoticeMaxSide) * 4) {
    return std::nullopt;
  }
  const auto size = static_cast<std::size_t>(stride) * h;
  if (size > kNoticeMaxPixels || data.size() < kNoticeHeaderSize + size) {
    return std::nullopt;
  }
  NoticeFrame frame;
  frame.root_width = static_cast<int>(root_w);
  frame.root_height = static_cast<int>(root_h);
  frame.x = x;
  frame.y = y;
  frame.image.width = static_cast<int>(w);
  frame.image.height = static_cast<int>(h);
  frame.image.stride = static_cast<int>(w) * 4;
  frame.image.pixels.resize(static_cast<std::size_t>(frame.image.stride) * h);
  // cairo keeps colour premultiplied by alpha; the marker blends straight alpha.
  for (std::uint32_t row = 0; row < h; ++row) {
    const auto *in = data.data() + kNoticeHeaderSize + static_cast<std::size_t>(row) * stride;
    auto *out = frame.image.pixels.data() + static_cast<std::size_t>(row) * frame.image.stride;
    for (std::uint32_t col = 0; col < w; ++col, in += 4, out += 4) {
      const unsigned a = in[3];
      if (a == 0) {
        std::fill(out, out + 4, std::uint8_t{0});
        continue;
      }
      for (int c = 0; c < 3; ++c) {
        out[c] = static_cast<std::uint8_t>(std::min(255u, (in[c] * 255u + a / 2) / a));
      }
      out[3] = static_cast<std::uint8_t>(a);
    }
  }
  if (!v2) {
    return frame;
  }
  // A trailer cut short (a count promising an item the rename did not include)
  // is no frame: half a menu must not become a tap target.
  std::size_t at = kNoticeHeaderSize + size;
  if (data.size() < at + 4) {
    return std::nullopt;
  }
  const auto count = u32(data, at);
  at += 4;
  if (count > kNoticeMaxItems || data.size() < at + static_cast<std::size_t>(count) * kNoticeItemSize) {
    return std::nullopt;
  }
  frame.items.reserve(count);
  for (std::uint32_t i = 0; i < count; ++i, at += kNoticeItemSize) {
    // The id is the bytes before the first zero; overlay.py only writes ids the
    // menu op allowed, so anything else is a broken file, not a tap target.
    std::string id;
    while (id.size() < 16 && data[at + id.size()] != 0) {
      const auto c = data[at + id.size()];
      if (!((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z'))) {
        return std::nullopt;
      }
      id.push_back(static_cast<char>(c));
    }
    const auto iw = u32(data, at + 24);
    const auto ih = u32(data, at + 28);
    if (id.empty() || !side_ok(iw) || !side_ok(ih)) {
      return std::nullopt;
    }
    frame.items.push_back(NoticeItem{std::move(id), i32(data, at + 16), i32(data, at + 20),
                                     static_cast<int>(iw), static_cast<int>(ih)});
  }
  return frame;
}

const NoticeFrame *NoticeReader::poll() {
  struct stat seen {};
  if (::stat(path_.c_str(), &seen) != 0) {
    // No file: nothing shows (the daemon removes it when a notice is over).
    frame_.reset();
    known_ = false;
    return nullptr;
  }
  const auto mtime_ns = static_cast<std::int64_t>(seen.st_mtim.tv_sec) * 1'000'000'000 + seen.st_mtim.tv_nsec;
  if (known_ && seen.st_ino == ino_ && mtime_ns == mtime_ns_ && seen.st_size == size_) {
    return frame_ ? &*frame_ : nullptr;
  }
  // Open, then take the identity from the open file: a rename between the stat
  // and the open must not pair one frame's bytes with another's identity.
  const int fd = ::open(path_.c_str(), O_RDONLY | O_CLOEXEC);
  if (fd < 0) {
    frame_.reset();
    known_ = false;
    return nullptr;
  }
  struct stat opened {};
  std::vector<std::uint8_t> bytes;
  bool read_all = false;
  if (::fstat(fd, &opened) == 0 && opened.st_size >= 0 &&
      static_cast<std::size_t>(opened.st_size) <= kNoticeHeaderSize + kNoticeMaxPixels + kNoticeMaxTrailer) {
    bytes.resize(static_cast<std::size_t>(opened.st_size));
    std::size_t got = 0;
    while (got < bytes.size()) {
      const auto n = ::read(fd, bytes.data() + got, bytes.size() - got);
      if (n < 0 && errno == EINTR) {
        continue;
      }
      if (n <= 0) {
        break;
      }
      got += static_cast<std::size_t>(n);
    }
    read_all = got == bytes.size();
  }
  ::close(fd);
  known_ = true;
  ino_ = opened.st_ino;
  mtime_ns_ = static_cast<std::int64_t>(opened.st_mtim.tv_sec) * 1'000'000'000 + opened.st_mtim.tv_nsec;
  size_ = opened.st_size;
  frame_ = read_all ? parse_notice_frame(bytes) : std::nullopt;
  ++seq_;
  return frame_ ? &*frame_ : nullptr;
}

const MarkerImage *NoticeReader::scaled_for(int width, int height, int &x, int &y) {
  if (!frame_ || width <= 0 || height <= 0) {
    return nullptr;
  }
  if (frame_->root_width == width && frame_->root_height == height) {
    x = frame_->x;
    y = frame_->y;
    return &frame_->image;
  }
  if (scaled_seq_ != seq_ || scaled_width_ != width || scaled_height_ != height) {
    // The capture is the root shrunk on the GPU (a 4K screen streamed at
    // 1080p): the same share of the picture, at the same place.
    const double sx = static_cast<double>(width) / frame_->root_width;
    const double sy = static_cast<double>(height) / frame_->root_height;
    const int w = std::max(1, static_cast<int>(std::lround(frame_->image.width * sx)));
    const int h = std::max(1, static_cast<int>(std::lround(frame_->image.height * sy)));
    scaled_ = scale_image(frame_->image, w, h);
    scaled_x_ = static_cast<int>(std::lround(frame_->x * sx));
    scaled_y_ = static_cast<int>(std::lround(frame_->y * sy));
    scaled_seq_ = seq_;
    scaled_width_ = width;
    scaled_height_ = height;
  }
  x = scaled_x_;
  y = scaled_y_;
  return &scaled_;
}

std::vector<NoticeItem> NoticeReader::items_for(int width, int height) const {
  if (!frame_ || width <= 0 || height <= 0) {
    return {};
  }
  std::vector<NoticeItem> items = frame_->items;
  if (frame_->root_width == width && frame_->root_height == height) {
    return items;
  }
  // The same share of the picture as scaled_for: a box at the same place and
  // size on a smaller capture, so a tap in stream pixels finds its item.
  const double sx = static_cast<double>(width) / frame_->root_width;
  const double sy = static_cast<double>(height) / frame_->root_height;
  for (auto &item : items) {
    item.x = static_cast<int>(std::lround(item.x * sx));
    item.y = static_cast<int>(std::lround(item.y * sy));
    item.width = std::max(1, static_cast<int>(std::lround(item.width * sx)));
    item.height = std::max(1, static_cast<int>(std::lround(item.height * sy)));
  }
  return items;
}

} // namespace couchdogs
