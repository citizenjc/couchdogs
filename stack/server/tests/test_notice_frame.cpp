// A device screen's own notices, read from its overlay's frame file (ADR 0036).
//
// Ours, not copied. The layout is overlay.py's encode_frame; a Python test
// checks the two agree on the header.

#include <catch2/catch_test_macros.hpp>

#include <array>
#include <algorithm>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <random>
#include <string>
#include <tuple>
#include <vector>

#include <notice_frame.hpp>

namespace {

void put32(std::vector<std::uint8_t> &out, std::uint32_t value) {
  for (int i = 0; i < 4; ++i) {
    out.push_back(static_cast<std::uint8_t>(value >> (8 * i)));
  }
}

/// A frame the way overlay.py writes one: `w` x `h` pixels of one premultiplied
/// BGRA colour, rows padded to `stride`.
std::vector<std::uint8_t> frame_bytes(int root_w, int root_h, int x, int y, int w, int h, int stride,
                                      std::array<std::uint8_t, 4> bgra) {
  std::vector<std::uint8_t> out(couchdogs::kNoticeMagic, couchdogs::kNoticeMagic + 8);
  for (const auto value : {root_w, root_h, x, y, w, h, stride, 0}) {
    put32(out, static_cast<std::uint32_t>(value));
  }
  for (int row = 0; row < h; ++row) {
    for (int col = 0; col < stride / 4; ++col) {
      out.insert(out.end(), bgra.begin(), bgra.end());
    }
  }
  return out;
}

/// The same frame with the v2 magic and the menu's item trailer: a count, then
/// each id padded to 16 bytes and its box in root pixels.
std::vector<std::uint8_t> frame_bytes_v2(
    int root_w, int root_h, int x, int y, int w, int h, int stride, std::array<std::uint8_t, 4> bgra,
    const std::vector<std::tuple<std::string, int, int, int, int>> &items) {
  auto out = frame_bytes(root_w, root_h, x, y, w, h, stride, bgra);
  std::memcpy(out.data(), couchdogs::kNoticeMagicV2, 8);
  put32(out, static_cast<std::uint32_t>(items.size()));
  for (const auto &[id, ix, iy, iw, ih] : items) {
    std::array<std::uint8_t, 16> raw{};
    std::memcpy(raw.data(), id.data(), std::min<std::size_t>(id.size(), raw.size()));
    out.insert(out.end(), raw.begin(), raw.end());
    put32(out, static_cast<std::uint32_t>(ix));
    put32(out, static_cast<std::uint32_t>(iy));
    put32(out, static_cast<std::uint32_t>(iw));
    put32(out, static_cast<std::uint32_t>(ih));
  }
  return out;
}

std::filesystem::path temp_dir() {
  std::random_device random;
  auto dir = std::filesystem::temp_directory_path() / ("couchdogs-notice-" + std::to_string(random()));
  std::filesystem::create_directories(dir);
  return dir;
}

void write_file(const std::filesystem::path &path, const std::vector<std::uint8_t> &bytes) {
  // Like overlay.py's publish: a new file renamed over the old one.
  const auto tmp = path.string() + ".tmp";
  std::ofstream(tmp, std::ios::binary).write(reinterpret_cast<const char *>(bytes.data()),
                                              static_cast<std::streamsize>(bytes.size()));
  std::filesystem::rename(tmp, path);
}

} // namespace

TEST_CASE("a notice frame is read where it was drawn, its colour unpremultiplied", "[notice]") {
  // Half-transparent white as cairo keeps it: 128 of each colour at alpha 128.
  const auto bytes = frame_bytes(1920, 1080, 12, 14, 3, 2, 16, {128, 128, 128, 128});
  const auto frame = couchdogs::parse_notice_frame(bytes);
  REQUIRE(frame.has_value());
  CHECK(frame->root_width == 1920);
  CHECK(frame->root_height == 1080);
  CHECK(frame->x == 12);
  CHECK(frame->y == 14);
  CHECK(frame->image.width == 3);
  CHECK(frame->image.height == 2);
  CHECK(frame->image.stride == 12); // the padding is dropped
  CHECK(frame->image.pixels[0] == 255);
  CHECK(frame->image.pixels[3] == 128);
}

TEST_CASE("a clear pixel stays clear", "[notice]") {
  const auto frame = couchdogs::parse_notice_frame(frame_bytes(64, 64, 0, 0, 1, 1, 4, {9, 9, 9, 0}));
  REQUIRE(frame.has_value());
  CHECK(frame->image.pixels == std::vector<std::uint8_t>{0, 0, 0, 0});
}

TEST_CASE("a broken notice frame is no notice, never a crash", "[notice]") {
  const auto good = frame_bytes(64, 64, 0, 0, 2, 2, 8, {0, 0, 0, 255});
  REQUIRE(couchdogs::parse_notice_frame(good).has_value());

  auto cut = good;
  cut.pop_back();
  CHECK_FALSE(couchdogs::parse_notice_frame(cut).has_value());

  auto magic = good;
  magic[0] = 'X';
  CHECK_FALSE(couchdogs::parse_notice_frame(magic).has_value());

  CHECK_FALSE(couchdogs::parse_notice_frame(frame_bytes(64, 64, 0, 0, 2, 2, 4, {})).has_value()); // short rows
  CHECK_FALSE(couchdogs::parse_notice_frame(frame_bytes(0, 64, 0, 0, 1, 1, 4, {})).has_value());   // no root
  std::vector<std::uint8_t> huge(couchdogs::kNoticeMagic, couchdogs::kNoticeMagic + 8);
  for (const auto value : {64, 64, 0, 0, 9000, 1, 36000, 0}) {
    put32(huge, static_cast<std::uint32_t>(value));
  }
  CHECK_FALSE(couchdogs::parse_notice_frame(huge).has_value());
  CHECK_FALSE(couchdogs::parse_notice_frame(std::vector<std::uint8_t>{}).has_value());
}

TEST_CASE("the reader follows the file: shown, replaced, gone", "[notice]") {
  const auto dir = temp_dir();
  const auto path = dir / couchdogs::kNoticeFileName;
  couchdogs::NoticeReader reader(path);
  CHECK(reader.poll() == nullptr);
  CHECK(reader.seq() == 0);

  write_file(path, frame_bytes(64, 64, 1, 2, 2, 2, 8, {0, 0, 255, 255}));
  const auto *first = reader.poll();
  REQUIRE(first != nullptr);
  CHECK(first->x == 1);
  const auto seq = reader.seq();
  CHECK(seq != 0);
  // Unchanged file: the same notice, not read again.
  CHECK(reader.poll() == first);
  CHECK(reader.seq() == seq);

  write_file(path, frame_bytes(64, 64, 5, 2, 2, 2, 8, {0, 255, 0, 255}));
  const auto *second = reader.poll();
  REQUIRE(second != nullptr);
  CHECK(second->x == 5);
  CHECK(reader.seq() != seq);

  std::filesystem::remove(path);
  CHECK(reader.poll() == nullptr);
  CHECK(reader.seq() == 0);
  std::filesystem::remove_all(dir);
}

TEST_CASE("a notice drawn for the screen lands at the same place in a smaller capture", "[notice]") {
  const auto dir = temp_dir();
  const auto path = dir / couchdogs::kNoticeFileName;
  // A 4K screen streamed at 1080p: Gamescope shrinks the capture (frame.scale).
  write_file(path, frame_bytes(3840, 2160, 24, 24, 40, 20, 160, {0, 0, 255, 255}));
  couchdogs::NoticeReader reader(path);
  REQUIRE(reader.poll() != nullptr);
  int x = 0;
  int y = 0;
  const auto *image = reader.scaled_for(1920, 1080, x, y);
  REQUIRE(image != nullptr);
  CHECK(x == 12);
  CHECK(y == 12);
  CHECK(image->width == 20);
  CHECK(image->height == 10);
  // At the screen's own size: the frame as drawn.
  image = reader.scaled_for(3840, 2160, x, y);
  REQUIRE(image != nullptr);
  CHECK(x == 24);
  CHECK(image->width == 40);
  std::filesystem::remove_all(dir);
}

TEST_CASE("a v2 notice frame carries the menu's item boxes", "[notice]") {
  const auto bytes = frame_bytes_v2(1920, 1080, 10, 20, 4, 2, 16, {0, 0, 255, 255},
                                    {{"leave", 100, 50, 300, 80}, {"close", 420, 50, 300, 80}});
  const auto frame = couchdogs::parse_notice_frame(bytes);
  REQUIRE(frame.has_value());
  REQUIRE(frame->items.size() == 2);
  CHECK(frame->items[0].id == "leave");
  CHECK(frame->items[0].x == 100);
  CHECK(frame->items[0].y == 50);
  CHECK(frame->items[0].width == 300);
  CHECK(frame->items[0].height == 80);
  CHECK(frame->items[1].id == "close");
  CHECK(frame->items[1].x == 420);
  CHECK(frame->items[1].y == 50);
  CHECK(frame->items[1].width == 300);
  CHECK(frame->items[1].height == 80);
}

TEST_CASE("a v1 notice frame has no items", "[notice]") {
  const auto frame = couchdogs::parse_notice_frame(frame_bytes(64, 64, 0, 0, 2, 2, 8, {0, 0, 0, 255}));
  REQUIRE(frame.has_value());
  CHECK(frame->items.empty());
}

TEST_CASE("a v2 frame with a cut item trailer is no notice", "[notice]") {
  auto bytes = frame_bytes_v2(64, 64, 0, 0, 2, 2, 8, {0, 0, 0, 255},
                             {{"leave", 1, 1, 10, 10}, {"close", 20, 1, 10, 10}});
  // The count says two, but the second item is gone.
  bytes.resize(bytes.size() - couchdogs::kNoticeItemSize);
  CHECK_FALSE(couchdogs::parse_notice_frame(bytes).has_value());
}

TEST_CASE("a v2 frame with more items than the menu allows is no notice", "[notice]") {
  const auto bytes = frame_bytes_v2(
      64, 64, 0, 0, 2, 2, 8, {0, 0, 0, 255},
      {{"leave", 1, 1, 10, 10}, {"close", 20, 1, 10, 10}, {"close", 40, 1, 10, 10},
       {"close", 60, 1, 10, 10}, {"close", 80, 1, 10, 10}});
  CHECK_FALSE(couchdogs::parse_notice_frame(bytes).has_value());
}

TEST_CASE("notice item boxes land where the menu drew them in a smaller capture", "[notice]") {
  const auto dir = temp_dir();
  const auto path = dir / couchdogs::kNoticeFileName;
  write_file(path, frame_bytes_v2(1920, 1080, 0, 0, 2, 2, 8, {0, 0, 255, 255},
                                  {{"leave", 100, 50, 300, 80}}));
  couchdogs::NoticeReader reader(path);
  REQUIRE(reader.poll() != nullptr);

  const auto scaled = reader.items_for(1280, 720);
  REQUIRE(scaled.size() == 1);
  CHECK(scaled[0].id == "leave");
  CHECK(std::abs(scaled[0].x - 67) <= 1);
  CHECK(std::abs(scaled[0].y - 33) <= 1);
  CHECK(std::abs(scaled[0].width - 200) <= 1);
  CHECK(std::abs(scaled[0].height - 53) <= 1);

  // At the screen's own size: the box as drawn.
  const auto same = reader.items_for(1920, 1080);
  REQUIRE(same.size() == 1);
  CHECK(same[0].x == 100);
  CHECK(same[0].y == 50);
  CHECK(same[0].width == 300);
  CHECK(same[0].height == 80);
  std::filesystem::remove_all(dir);
}

TEST_CASE("a missing notice frame file means no menu items", "[notice]") {
  const auto dir = temp_dir();
  couchdogs::NoticeReader reader(dir / couchdogs::kNoticeFileName);
  CHECK(reader.poll() == nullptr);
  CHECK(reader.items_for(1920, 1080).empty());
  std::filesystem::remove_all(dir);
}
