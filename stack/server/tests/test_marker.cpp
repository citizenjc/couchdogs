// Couchdogs' "On the TV" marker (M6c): the blend math, the scale, the pill's
// timing, and the art itself.
//
// Ours, not copied (marker.hpp has the design): the case names say what the
// owner's mockup promises, so a regression reads as a broken promise rather than
// as a changed number.

#include <catch2/catch_approx.hpp>
#include <catch2/catch_test_macros.hpp>

#include <algorithm>
#include <array>
#include <chrono>
#include <cstdint>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <stdexcept>
#include <tuple>
#include <vector>

#include <marker.hpp>

using namespace std::chrono_literals;

namespace {

using couchdogs::MarkerImage;

MarkerImage solid(int width, int height, std::array<std::uint8_t, 4> bgra) {
  MarkerImage image;
  image.width = width;
  image.height = height;
  image.stride = width * 4;
  image.pixels.resize(static_cast<std::size_t>(image.stride) * static_cast<std::size_t>(height));
  for (int y = 0; y < height; ++y) {
    for (int x = 0; x < width; ++x) {
      std::copy(bgra.begin(), bgra.end(), image.pixels.begin() +
                                            static_cast<std::ptrdiff_t>(y * image.stride + x * 4));
    }
  }
  return image;
}

/// A frame's pixels with `padding` bytes of filler after every row, so a case can
/// tell whether the blend used the stride or assumed width * 4.
struct TestFrame {
  explicit TestFrame(int width, int height, std::uint8_t fill = 0x20, int padding = 0)
      : width(width), height(height), padding(padding), stride(width * 4 + padding) {
    pixels.assign(static_cast<std::size_t>(stride) * static_cast<std::size_t>(height), fill);
    for (int y = 0; y < height; ++y) {
      std::fill_n(pixels.begin() + static_cast<std::ptrdiff_t>(y * stride + width * 4), padding,
                  std::uint8_t{0xEE});
    }
  }

  std::array<std::uint8_t, 4> at(int x, int y) const {
    std::array<std::uint8_t, 4> bgra{};
    std::copy_n(pixels.begin() + static_cast<std::ptrdiff_t>(y * stride + x * 4), 4, bgra.begin());
    return bgra;
  }

  int width = 0;
  int height = 0;
  int padding = 0;
  int stride = 0;
  std::vector<std::uint8_t> pixels;
};

/// What source-over blending gives for one channel, so a case states the blend
/// it expects rather than a number copied from a trial run.
std::uint8_t over(unsigned source, unsigned alpha, unsigned destination) {
  return static_cast<std::uint8_t>((source * alpha + destination * (255 - alpha) + 127) / 255);
}

} // namespace

TEST_CASE("the marker blends over a frame with straight alpha", "[marker]") {
  TestFrame frame(8, 4);
  const auto red = solid(2, 2, {0, 0, 255, 255}); // BGRA
  couchdogs::blend_bgra(frame.pixels, frame.stride, frame.width, frame.height, red, 1, 1);

  // Opaque: the frame shows the art and nothing else.
  CHECK(frame.at(1, 1) == std::array<std::uint8_t, 4>{0, 0, 255, 0x20});
  CHECK(frame.at(2, 2) == std::array<std::uint8_t, 4>{0, 0, 255, 0x20});
  // Outside the art: untouched.
  CHECK(frame.at(0, 0) == std::array<std::uint8_t, 4>{0x20, 0x20, 0x20, 0x20});
  CHECK(frame.at(3, 3) == std::array<std::uint8_t, 4>{0x20, 0x20, 0x20, 0x20});

  // Half alpha: the pill's background is 0.85, and the frame shows through.
  const auto translucent = solid(2, 2, {255, 0, 0, 128});
  couchdogs::blend_bgra(frame.pixels, frame.stride, frame.width, frame.height, translucent, 4, 0);
  CHECK(frame.at(4, 0)[0] == over(255, 128, 0x20));
  CHECK(frame.at(4, 0)[1] == over(0, 128, 0x20));
  CHECK(frame.at(4, 0)[2] == over(0, 128, 0x20));

  // Fully transparent: not one byte changes, the frame's fourth byte included.
  const auto nothing = solid(2, 2, {9, 9, 9, 0});
  const auto before = frame.pixels;
  couchdogs::blend_bgra(frame.pixels, frame.stride, frame.width, frame.height, nothing, 0, 0);
  CHECK(frame.pixels == before);
}

TEST_CASE("the blend's opacity scales the art's own alpha", "[marker]") {
  // The crossfade draws the words and the ring at partial opacity.
  TestFrame frame(4, 1);
  const auto red = solid(1, 1, {0, 0, 255, 255});
  couchdogs::blend_bgra(frame.pixels, frame.stride, frame.width, frame.height, red, 0, 0, 128);
  CHECK(frame.at(0, 0)[2] == over(255, 128, 0x20));
  CHECK(frame.at(0, 0)[0] == over(0, 128, 0x20));
  CHECK(frame.at(0, 0)[3] == 0x20);
  // Half of a half: 128 * 128 / 255 rounds to 64.
  const auto half = solid(1, 1, {0, 0, 255, 128});
  couchdogs::blend_bgra(frame.pixels, frame.stride, frame.width, frame.height, half, 1, 0, 128);
  CHECK(frame.at(1, 0)[2] == over(255, 64, 0x20));
  // None at all: not one byte changes; out of range is clamped.
  const auto before = frame.pixels;
  couchdogs::blend_bgra(frame.pixels, frame.stride, frame.width, frame.height, red, 2, 0, 0);
  couchdogs::blend_bgra(frame.pixels, frame.stride, frame.width, frame.height, red, 2, 0, -9);
  CHECK(frame.pixels == before);
  couchdogs::blend_bgra(frame.pixels, frame.stride, frame.width, frame.height, red, 3, 0, 999);
  CHECK(frame.at(3, 0) == std::array<std::uint8_t, 4>{0, 0, 255, 0x20});
}

TEST_CASE("the blend clips the marker to the frame", "[marker]") {
  TestFrame frame(8, 4);
  const auto art = solid(4, 4, {10, 20, 30, 255});

  // Half off the top left: only the part inside the frame lands.
  couchdogs::blend_bgra(frame.pixels, frame.stride, frame.width, frame.height, art, -2, -2);
  CHECK(frame.at(0, 0) == std::array<std::uint8_t, 4>{10, 20, 30, 0x20});
  CHECK(frame.at(1, 1) == std::array<std::uint8_t, 4>{10, 20, 30, 0x20});
  CHECK(frame.at(2, 2) == std::array<std::uint8_t, 4>{0x20, 0x20, 0x20, 0x20});

  // Past the bottom right: the inside part still lands.
  TestFrame second(8, 4);
  couchdogs::blend_bgra(second.pixels, second.stride, second.width, second.height, art, 6, 2);
  CHECK(second.at(6, 2) == std::array<std::uint8_t, 4>{10, 20, 30, 0x20});
  CHECK(second.at(7, 3) == std::array<std::uint8_t, 4>{10, 20, 30, 0x20});

  // Entirely outside: nothing.
  TestFrame third(8, 4);
  couchdogs::blend_bgra(third.pixels, third.stride, third.width, third.height, art, 20, 20);
  CHECK(third.at(7, 3) == std::array<std::uint8_t, 4>{0x20, 0x20, 0x20, 0x20});
}

TEST_CASE("the blend honours a stride with padding", "[marker]") {
  TestFrame frame(8, 4, 0x20, 16);
  const auto art = solid(8, 4, {1, 2, 3, 255});
  couchdogs::blend_bgra(frame.pixels, frame.stride, frame.width, frame.height, art, 0, 0);
  for (int y = 0; y < frame.height; ++y) {
    CHECK(frame.at(0, y) == std::array<std::uint8_t, 4>{1, 2, 3, 0x20});
    CHECK(frame.at(7, y) == std::array<std::uint8_t, 4>{1, 2, 3, 0x20});
    // The padding after each row is not part of the picture, so it stays filler:
    // a blend that assumed width * 4 would have written into it.
    for (int byte = 0; byte < frame.padding; ++byte) {
      CHECK(frame.pixels[static_cast<std::size_t>(y * frame.stride + frame.width * 4 + byte)] == 0xEE);
    }
  }
}

TEST_CASE("the blend refuses a buffer smaller than the frame", "[marker]") {
  std::vector<std::uint8_t> too_small(32, 0);
  const auto art = solid(2, 2, {1, 2, 3, 255});
  CHECK_THROWS_AS(couchdogs::blend_bgra(too_small, 32, 8, 4, art, 0, 0), std::invalid_argument);
  // A stride that cannot hold the width is a bug in the caller, not a frame.
  CHECK_THROWS_AS(couchdogs::blend_bgra(too_small, 8, 8, 4, art, 0, 0), std::invalid_argument);
}

TEST_CASE("the scale keeps an image's colour and softens its edge", "[marker]") {
  const auto wide = solid(2, 2, {40, 50, 60, 200});
  const auto bigger = couchdogs::scale_image(wide, 4, 4);
  REQUIRE(bigger.width == 4);
  REQUIRE(bigger.height == 4);
  for (int y = 0; y < 4; ++y) {
    for (int x = 0; x < 4; ++x) {
      const auto *pixel = bigger.row(y) + x * 4;
      CHECK(pixel[0] == 40);
      CHECK(pixel[1] == 50);
      CHECK(pixel[2] == 60);
      CHECK(pixel[3] == 200);
    }
  }

  // One opaque red pixel beside a transparent one: the average gets alpha, and
  // the colour stays red rather than fading towards the transparent pixel's
  // black, which is what straight-alpha averaging would do.
  MarkerImage edge;
  edge.width = 2;
  edge.height = 1;
  edge.stride = 8;
  edge.pixels = {0, 0, 255, 255, 0, 0, 0, 0};
  const auto scaled = couchdogs::scale_image(edge, 4, 1);
  for (int x = 0; x < 4; ++x) {
    const auto *pixel = scaled.row(0) + x * 4;
    if (pixel[3] > 0) {
      CHECK(pixel[2] == 255);
      CHECK(pixel[0] == 0);
    }
  }
  // Halved: the transparent half pulled the alpha down.
  const auto *middle = scaled.row(0) + 4;
  CHECK(middle[3] < 255);
}

TEST_CASE("the ring waits for the joined screen's toast, and nothing on its own screen",
          "[marker]") {
  using couchdogs::kMarkerFade;
  using couchdogs::kMarkerQuiet;
  // Not joined: a device's own screen is never marked.
  CHECK(couchdogs::marker_state(false, 0ms) == couchdogs::MarkerState::none);
  CHECK(couchdogs::marker_state(false, 3600s) == couchdogs::MarkerState::none);
  // Joined: nothing while the joined screen's own toast speaks, then the ring,
  // which starts fading in so it is whole when the quiet time ends.
  CHECK(couchdogs::marker_state(true, 0ms) == couchdogs::MarkerState::none);
  CHECK(couchdogs::marker_state(true, kMarkerQuiet - kMarkerFade - 1ms) == couchdogs::MarkerState::none);
  CHECK(couchdogs::marker_state(true, kMarkerQuiet - kMarkerFade) == couchdogs::MarkerState::badge);
  CHECK(couchdogs::marker_state(true, kMarkerQuiet) == couchdogs::MarkerState::badge);
  CHECK(couchdogs::marker_state(true, 3600s) == couchdogs::MarkerState::badge);
  // The quiet time is the stream's setting, so a test does not wait for it; one
  // shorter than the fade fades from the start.
  CHECK(couchdogs::marker_state(true, 0ms, 0ms) == couchdogs::MarkerState::badge);
  CHECK(couchdogs::marker_state(true, 0ms, 150ms) == couchdogs::MarkerState::badge);
  CHECK(couchdogs::marker_state(true, 100ms, 600ms, 300ms) == couchdogs::MarkerState::none);
  CHECK(couchdogs::marker_state(true, 300ms, 600ms, 300ms) == couchdogs::MarkerState::badge);
}

TEST_CASE("the ring fades in during the quiet time's last moments", "[marker]") {
  using couchdogs::kMarkerFadeSteps;
  using couchdogs::marker_fade_step;
  // The fade ends where the quiet time ends: after it the ring is whole.
  const auto start = couchdogs::kMarkerQuiet - couchdogs::kMarkerFade;
  CHECK(marker_fade_step(0ms) == -1);
  CHECK(marker_fade_step(start - 1ms) == -1);
  CHECK(marker_fade_step(start) == 0);
  CHECK(marker_fade_step(couchdogs::kMarkerQuiet - 1ms) == kMarkerFadeSteps - 1);
  CHECK(marker_fade_step(couchdogs::kMarkerQuiet) == -1);
  CHECK(marker_fade_step(3600s) == -1);
  // Evenly spaced: half way through is the middle step.
  CHECK(marker_fade_step(start + couchdogs::kMarkerFade / 2) == kMarkerFadeSteps / 2);
  // A quiet time shorter than the fade fades all along; none, no fade.
  CHECK(marker_fade_step(0ms, 150ms) == 0);
  CHECK(marker_fade_step(149ms, 150ms) == kMarkerFadeSteps - 1);
  CHECK(marker_fade_step(0ms, 0ms) == -1);
  CHECK(marker_fade_step(10ms, 150ms, 0ms) == -1);
}

TEST_CASE("a fading ring shows more of itself with every step", "[marker]") {
  couchdogs::Marker marker(couchdogs::marker_art());
  // A point on the ring's stroke: 12 px margin, the stroke at its left edge.
  const int x = 12 + 2;
  const int y = 12 + 36;
  const auto away = [](const TestFrame &frame, int px, int py) {
    int sum = 0;
    for (int c = 0; c < 3; ++c) {
      sum += std::abs(static_cast<int>(frame.at(px, py)[c]) - 0x20);
    }
    return sum;
  };
  TestFrame early(320, 1080);
  marker.draw(early.pixels, early.width, early.height, early.stride, couchdogs::MarkerState::badge, -1, 0);
  TestFrame late(320, 1080);
  marker.draw(late.pixels, late.width, late.height, late.stride, couchdogs::MarkerState::badge, -1,
              couchdogs::kMarkerFadeSteps - 1);
  TestFrame whole(320, 1080);
  marker.draw(whole.pixels, whole.width, whole.height, whole.stride, couchdogs::MarkerState::badge);
  CHECK(away(early, x, y) > 0); // the first step already shows a little
  CHECK(away(late, x, y) > away(early, x, y));
  CHECK(away(whole, x, y) > away(late, x, y)); // the last step is not yet whole
  // A hold wins over the fade, also during the quiet time: the frame is the hold's.
  TestFrame hold(320, 1080);
  marker.draw(hold.pixels, hold.width, hold.height, hold.stride, couchdogs::MarkerState::badge, 3, 4);
  TestFrame hold_only(320, 1080);
  marker.draw(hold_only.pixels, hold_only.width, hold_only.height, hold_only.stride,
              couchdogs::MarkerState::badge, 3);
  CHECK(hold.pixels == hold_only.pixels);
  TestFrame quiet_hold(320, 1080);
  marker.draw(quiet_hold.pixels, quiet_hold.width, quiet_hold.height, quiet_hold.stride,
              couchdogs::MarkerState::none, 3);
  CHECK(quiet_hold.pixels == hold_only.pixels);
}

TEST_CASE("a hold picks the frame that matches its elapsed time", "[marker]") {
  // The badge is frame 0, the full pill the last one, evenly spaced between.
  CHECK(couchdogs::leave_frame(0ms, 1000ms) == 0);
  CHECK(couchdogs::leave_frame(-5ms, 1000ms) == 0);
  CHECK(couchdogs::leave_frame(1000ms, 1000ms) == couchdogs::kLeaveFrames - 1);
  CHECK(couchdogs::leave_frame(9s, 1000ms) == couchdogs::kLeaveFrames - 1);
  CHECK(couchdogs::leave_frame(500ms, 1000ms) == couchdogs::kLeaveFrames / 2);
  // A duration of nothing is a badge, never a divide by zero.
  CHECK(couchdogs::leave_frame(50ms, 0ms) == 0);
}

TEST_CASE("the baked art is the mockup's ring and hold frames", "[marker]") {
  const auto &art = couchdogs::marker_art();
  CHECK(art.badge.width == 72);
  CHECK(art.badge.height == 72);
  // One frame per step of a hold, the first the badge itself.
  REQUIRE(art.leave.size() == static_cast<std::size_t>(couchdogs::kLeaveFrames));
  CHECK(art.leave.front().width == 72);
  CHECK(art.leave.back().width > art.leave.front().width);

  // The badge is a circle: 72 wide, and its middle row starts with the border,
  // the focus orange (B 73, G 119, R 252), opaque.
  const auto *middle = art.badge.row(36);
  CHECK(middle[0] == 73);
  CHECK(middle[1] == 119);
  CHECK(middle[2] == 252);
  CHECK(middle[3] == 255);
  // The ring's hole is the charcoal rgba(18, 19, 24, 0.85), not the border
  // orange: the middle of the badge is inside the annulus.
  const auto *hole = art.badge.row(36) + 36 * 4;
  CHECK(hole[3] == 217);
}

TEST_CASE("the marker draws at the top edge and scales with the frame", "[marker]") {
  couchdogs::Marker marker(couchdogs::marker_art());
  const std::array<std::uint8_t, 4> fill{0x20, 0x20, 0x20, 0x20};

  // 1080p: the ring at its drawn size, 12 px in from the left and the top, the
  // same corner as the joined screen's own pill.
  TestFrame full(320, 1080);
  marker.draw(full.pixels, full.width, full.height, full.stride, couchdogs::MarkerState::badge);
  CHECK(full.at(12 + 36, 11) == fill);
  CHECK(full.at(12 + 36, 12 + 72) == fill);
  CHECK(full.at(12 + 2, 12 + 36)[3] == 0x20); // on the stroke: blended, X kept
  CHECK(full.at(12 + 2, 12 + 36) != fill);

  // 720p: two thirds of the size and of the margin, so the ring still reads the
  // same against the picture. Measured down its middle column.
  TestFrame small(200, 720);
  marker.draw(small.pixels, small.width, small.height, small.stride, couchdogs::MarkerState::badge);
  int first = -1;
  int last = -1;
  for (int y = 0; y < small.height; ++y) {
    if (small.at(8 + 24, y) != fill) {
      if (first < 0) {
        first = y;
      }
      last = y;
    }
  }
  CHECK(first == 8);             // 12 * 720 / 1080
  CHECK(last - first + 1 == 48); // 72 * 720 / 1080, the art's own height

  // Nothing for a device on its own screen, or in the quiet time.
  TestFrame untouched(64, 64);
  marker.draw(untouched.pixels, untouched.width, untouched.height, untouched.stride,
              couchdogs::MarkerState::none);
  CHECK(untouched.pixels == TestFrame(64, 64).pixels);
}

TEST_CASE("the pointer is drawn with its tip on the position, scaled with the frame", "[marker]") {
  couchdogs::Marker marker(couchdogs::marker_art());
  const std::array<std::uint8_t, 4> fill{0x20, 0x20, 0x20, 0x20};

  // 1080p: the art at its own size. Inside the arrow, below and right of the
  // tip, is the warm white fill; left of the tip and above it the picture.
  TestFrame full(200, 1080);
  marker.draw_pointer(full.pixels, full.width, full.height, full.stride, 100, 500);
  CHECK(full.at(100 + 4, 500 + 12)[2] > 0xE0);
  CHECK(full.at(100 + 4, 500 + 12)[0] > 0xD0);
  CHECK(full.at(100 - 4, 500) == fill);
  CHECK(full.at(100, 500 - 4) == fill);
  CHECK(full.at(100 + 40, 500 + 10) == fill);

  // 540p: half the size, so the same spot in the arrow is half as far.
  TestFrame half(200, 540);
  marker.draw_pointer(half.pixels, half.width, half.height, half.stride, 100, 250);
  CHECK(half.at(100 + 2, 250 + 6)[2] > 0x90);
  CHECK(half.at(100 + 20, 250 + 5) == fill);

  // At the frame's corner the arrow is clipped, not written past the buffer.
  TestFrame corner(64, 64);
  marker.draw_pointer(corner.pixels, corner.width, corner.height, corner.stride, 63, 63);
  CHECK(corner.pixels.size() == TestFrame(64, 64).pixels.size());
}

TEST_CASE("a PNG that is not one is refused", "[marker]") {
  const std::array<std::uint8_t, 12> junk{0x89, 'P', 'N', 'G', 0x0d, 0x0a, 0x1a, 0x0a, 1, 2, 3, 4};
  CHECK_THROWS_AS(couchdogs::decode_png_bgra(junk), std::runtime_error);
}

// Writes the ring onto a 1080p and a 720p frame, as raw BGRA (the frames'
// own layout), so they can be turned into PNGs and looked at. Hidden, so a plain
// ctest run skips it:
//
//   MARKER_PREVIEW_DIR=/home/paseo/.tmp/couchdogs/marker-preview server_tests "[.preview]"
TEST_CASE("renders preview frames", "[.preview]") {
  const auto directory = std::getenv("MARKER_PREVIEW_DIR");
  if (directory == nullptr) {
    SUCCEED("MARKER_PREVIEW_DIR is not set");
    return;
  }
  std::filesystem::create_directories(directory);
  couchdogs::Marker marker(couchdogs::marker_art());

  for (const auto &[height, state, name] :
       {std::tuple{1080, couchdogs::MarkerState::badge, "badge-1920x1080"},
        std::tuple{720, couchdogs::MarkerState::badge, "badge-1280x720"}}) {
    const int width = height * 16 / 9;
    TestFrame frame(width, height);
    // A dark picture with a gradient, so the ring's translucency shows.
    for (int y = 0; y < height; ++y) {
      for (int x = 0; x < width; ++x) {
        auto *pixel = frame.pixels.data() + static_cast<std::ptrdiff_t>(y * frame.stride + x * 4);
        pixel[0] = static_cast<std::uint8_t>(40 + 60 * y / height);
        pixel[1] = static_cast<std::uint8_t>(46 + 50 * x / width);
        pixel[2] = static_cast<std::uint8_t>(80 + 40 * y / height);
      }
    }
    marker.draw(frame.pixels, frame.width, frame.height, frame.stride, state);
    const std::filesystem::path path = std::filesystem::path(directory) / (std::string(name) + ".bgra");
    std::ofstream file(path, std::ios::binary | std::ios::trunc);
    file.write(reinterpret_cast<const char *>(frame.pixels.data()),
               static_cast<std::streamsize>(frame.pixels.size()));
    CHECK(file.good());
  }

  // The hold, near its end: the ring has grown into "Leave" with a full meter.
  TestFrame frame(1920, 1080);
  marker.draw(frame.pixels, frame.width, frame.height, frame.stride,
              couchdogs::MarkerState::badge, couchdogs::kLeaveFrames - 1);
  const std::filesystem::path path = std::filesystem::path(directory) / "leave-1920x1080.bgra";
  std::ofstream file(path, std::ios::binary | std::ios::trunc);
  file.write(reinterpret_cast<const char *>(frame.pixels.data()),
             static_cast<std::streamsize>(frame.pixels.size()));
  CHECK(file.good());
}
