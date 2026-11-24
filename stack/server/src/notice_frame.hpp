// A device screen's own notices, for its own stream only (ADR 0036).
//
// Ours, not copied. A device screen's overlay daemon maps no window (whatever
// Gamescope composites is what a guest that joined this screen watches), so it
// writes each frame of its pill to "couchdogs-overlay.frame" in the screen's run
// directory instead (stack/images/screen/overlay.py, encode_frame). The stream
// of that device reads the file and blends it in: the device sees its notices,
// nobody watching its screen does.
//
// The file, little endian, replaced in one rename and removed when nothing shows:
//
//   "CDNOTE01"   8 bytes
//   root_w, root_h  u32   the X root the pill was drawn for
//   x, y            i32   the pill's box on that root
//   w, h, stride    u32   the box's size and bytes per row
//   reserved        u32
//   pixels          h * stride bytes of cairo ARGB32: B, G, R, A, premultiplied
//
// v2 ("CDNOTE02") is the same bytes, then the menu's item boxes, so a tap can
// be matched to what the pill drew without the server drawing anything:
//
//   count           u32   0..4
//   each item       32 bytes: id 16 bytes ASCII letters zero-padded, then
//                           x, y i32 and w, h u32 in root pixels
//
// A v1 file still reads, with no items.

#pragma once

#include <cstdint>
#include <filesystem>
#include <optional>
#include <span>
#include <string>
#include <utility>
#include <vector>

#include <marker.hpp>

namespace couchdogs {

inline constexpr char kNoticeMagic[] = "CDNOTE01";
inline constexpr char kNoticeMagicV2[] = "CDNOTE02";
inline constexpr std::size_t kNoticeHeaderSize = 40;
inline constexpr std::size_t kNoticeMaxItems = 4;
inline constexpr std::size_t kNoticeItemSize = 32;
/// The count and the most item boxes a v2 trailer can hold.
inline constexpr std::size_t kNoticeMaxTrailer = 4 + kNoticeMaxItems * kNoticeItemSize;
/// The largest side a root or a pill may have; a pill is far smaller, a bigger
/// number is a broken file.
inline constexpr int kNoticeMaxSide = 8192;
/// The largest pixel block read: a prompt at 4K is about 2 MB.
inline constexpr std::size_t kNoticeMaxPixels = 32u << 20;
inline constexpr const char *kNoticeFileName = "couchdogs-overlay.frame";

/// One menu item's box on the root the pill was drawn for, as overlay.py
/// reported it: the server only matches taps, it draws no menu.
struct NoticeItem {
  std::string id;
  int x = 0;
  int y = 0;
  int width = 0;
  int height = 0;
};

/// One notice frame: where it goes on the root it was drawn for, and its
/// pixels as straight-alpha BGRA (the marker's layout).
struct NoticeFrame {
  int root_width = 0;
  int root_height = 0;
  int x = 0;
  int y = 0;
  MarkerImage image;
  std::vector<NoticeItem> items;
};

/// The frame in `data`, or nothing when it is not a whole, sane frame. Never
/// throws: a broken file only means no notice on this tick.
std::optional<NoticeFrame> parse_notice_frame(std::span<const std::uint8_t> data);

/// Follows one screen's frame file. One thread uses a reader at a time (the
/// stream's video worker, like its Marker).
class NoticeReader {
public:
  explicit NoticeReader(std::filesystem::path path) : path_(std::move(path)) {}

  /// The file this reader follows: the control thread stats it to tell a shown
  /// menu from one whose file is already gone (tap_at).
  const std::filesystem::path &path() const { return path_; }

  /// The notice to show now, or nullptr. Reads the file again only when its
  /// inode, time or size changed, so a still notice costs one stat a tick.
  const NoticeFrame *poll();

  /// Changes whenever poll() starts answering another notice (0 for none):
  /// a stream's marked copy keys on it.
  std::uint64_t seq() const { return frame_ ? seq_ : 0; }

  /// The notice scaled from its root to a frame of `width` x `height` (a
  /// capture can be smaller than the root), with its position in that frame.
  /// Valid until the next call. nullptr when there is no notice.
  const MarkerImage *scaled_for(int width, int height, int &x, int &y);

  /// The menu's item boxes from the last poll(), scaled from their root to a
  /// frame of `width` x `height` exactly like scaled_for() scales the image.
  /// Empty when there is no notice (or a v1 one). Same thread as poll() (the
  /// stream's video worker); another thread reads a copy the video worker
  /// publishes after each poll(). Ids are letters only (overlay.py's menu op):
  /// any other id rejects the whole frame.
  std::vector<NoticeItem> items_for(int width, int height) const;

private:
  std::filesystem::path path_;
  bool known_ = false;
  std::uint64_t ino_ = 0;
  std::int64_t mtime_ns_ = 0;
  std::int64_t size_ = -1;
  std::optional<NoticeFrame> frame_;
  std::uint64_t seq_ = 0;
  std::uint64_t scaled_seq_ = 0;
  int scaled_width_ = 0;
  int scaled_height_ = 0;
  int scaled_x_ = 0;
  int scaled_y_ = 0;
  MarkerImage scaled_;
};

} // namespace couchdogs
