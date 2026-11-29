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

TEST_CASE("the pill shows its words, then the join ring, and nothing on its own screen",
          "[marker]") {
  // Not joined: a device's own screen is never marked.
  CHECK(couchdogs::marker_state(false, false, 0ms) == couchdogs::MarkerState::none);
  CHECK(couchdogs::marker_state(false, true, 0ms) == couchdogs::MarkerState::none);
  // Joined to the TV: "On the TV" for three seconds, then the ring.
  CHECK(couchdogs::marker_state(true, true, 0ms) == couchdogs::MarkerState::on_tv);
  CHECK(couchdogs::marker_state(true, true, 2999ms) == couchdogs::MarkerState::on_tv);
  CHECK(couchdogs::marker_state(true, true, 3000ms) == couchdogs::MarkerState::badge);
  CHECK(couchdogs::marker_state(true, true, 3600s) == couchdogs::MarkerState::badge);
  // Joined to another device's screen: its own words, then the same ring.
  CHECK(couchdogs::marker_state(true, false, 0ms) == couchdogs::MarkerState::on_screen);
  CHECK(couchdogs::marker_state(true, false, 3000ms) == couchdogs::MarkerState::badge);
  // The three seconds are the stream's setting, so a test does not wait for them.
  CHECK(couchdogs::marker_state(true, true, 200ms, 150ms) == couchdogs::MarkerState::badge);
  CHECK(couchdogs::marker_state(true, true, 100ms, 150ms) == couchdogs::MarkerState::on_tv);
  // A touch-only device on its own screen (ADR 0048): "Menu" for the same
  // three seconds, then the menu badge; it never shows the join ring.
  CHECK(couchdogs::marker_state(false, false, 0ms, couchdogs::kMarkerWords, true) ==
        couchdogs::MarkerState::menu_words);
  CHECK(couchdogs::marker_state(false, false, 2999ms, couchdogs::kMarkerWords, true) ==
        couchdogs::MarkerState::menu_words);
  CHECK(couchdogs::marker_state(false, false, 3000ms, couchdogs::kMarkerWords, true) ==
        couchdogs::MarkerState::menu_badge);
  CHECK(couchdogs::marker_state(false, false, 3600s, couchdogs::kMarkerWords, true) ==
        couchdogs::MarkerState::menu_badge);
  // No app in front, or joined: the menu flag is not asked at all.
  CHECK(couchdogs::marker_state(false, false, 0ms, couchdogs::kMarkerWords, false) ==
        couchdogs::MarkerState::none);
}

TEST_CASE("the words fade into the ring in their last moments", "[marker]") {
  using couchdogs::kMarkerFadeSteps;
  using couchdogs::marker_fade_step;
  // The fade ends where the words end: before it the words alone, after it the
  // badge alone (marker_state's switch), so neither ever jumps.
  const auto start = couchdogs::kMarkerWords - couchdogs::kMarkerFade;
  CHECK(marker_fade_step(0ms) == -1);
  CHECK(marker_fade_step(start - 1ms) == -1);
  CHECK(marker_fade_step(start) == 0);
  CHECK(marker_fade_step(couchdogs::kMarkerWords - 1ms) == kMarkerFadeSteps - 1);
  CHECK(marker_fade_step(couchdogs::kMarkerWords) == -1);
  CHECK(marker_fade_step(3600s) == -1);
  // Evenly spaced: half way through is the middle step.
  CHECK(marker_fade_step(start + couchdogs::kMarkerFade / 2) == kMarkerFadeSteps / 2);
  // Words shorter than the fade fade all along; no words, no fade.
  CHECK(marker_fade_step(0ms, 150ms) == 0);
  CHECK(marker_fade_step(149ms, 150ms) == kMarkerFadeSteps - 1);
  CHECK(marker_fade_step(0ms, 0ms) == -1);
  CHECK(marker_fade_step(10ms, 150ms, 0ms) == -1);
}

TEST_CASE("a fading pill shows less of its words with every step", "[marker]") {
  couchdogs::Marker marker(couchdogs::marker_art());
  // A point on the words, right of the ring: the badge never covers it.
  const int x = 12 + 200;
  const int y = 12 + 36;
  const auto away = [](const TestFrame &frame, int px, int py) {
    int sum = 0;
    for (int c = 0; c < 3; ++c) {
      sum += std::abs(static_cast<int>(frame.at(px, py)[c]) - 0x20);
    }
    return sum;
  };
  TestFrame words(320, 1080);
  marker.draw(words.pixels, words.width, words.height, words.stride, couchdogs::MarkerState::on_tv);
  TestFrame early(320, 1080);
  marker.draw(early.pixels, early.width, early.height, early.stride, couchdogs::MarkerState::on_tv, -1, 0);
  TestFrame late(320, 1080);
  marker.draw(late.pixels, late.width, late.height, late.stride, couchdogs::MarkerState::on_tv, -1,
              couchdogs::kMarkerFadeSteps - 1);
  REQUIRE(away(words, x, y) > 0);
  CHECK(away(words, x, y) > away(early, x, y));
  CHECK(away(early, x, y) > away(late, x, y));
  CHECK(away(late, x, y) > 0); // the badge alone is the frame after the fade
  // A hold wins over the fade: the frame is the hold's.
  TestFrame hold(320, 1080);
  marker.draw(hold.pixels, hold.width, hold.height, hold.stride, couchdogs::MarkerState::on_tv, 3, 4);
  TestFrame hold_only(320, 1080);
  marker.draw(hold_only.pixels, hold_only.width, hold_only.height, hold_only.stride,
              couchdogs::MarkerState::on_tv, 3);
  CHECK(hold.pixels == hold_only.pixels);
  // The badge has no words to fade.
  TestFrame badge(320, 1080);
  marker.draw(badge.pixels, badge.width, badge.height, badge.stride, couchdogs::MarkerState::badge, -1, 2);
  TestFrame badge_only(320, 1080);
  marker.draw(badge_only.pixels, badge_only.width, badge_only.height, badge_only.stride,
              couchdogs::MarkerState::badge);
  CHECK(badge.pixels == badge_only.pixels);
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

TEST_CASE("the ring rests at full brightness, then dims and stays dim", "[marker]") {
  using couchdogs::kMarkerDimAfter;
  using couchdogs::kMarkerDimOpacity;
  using couchdogs::kMarkerFade;
  using couchdogs::marker_dim_opacity;
  // Full until the wait is over: the ring the join left there stays as it is.
  CHECK(marker_dim_opacity(-5s) == 255);
  CHECK(marker_dim_opacity(0ms) == 255);
  CHECK(marker_dim_opacity(kMarkerDimAfter - 1ms) == 255);
  // Then down in the crossfade's steps, one part at a time, to its rest.
  CHECK(marker_dim_opacity(kMarkerDimAfter) < 255);
  CHECK(marker_dim_opacity(kMarkerDimAfter) > kMarkerDimOpacity);
  CHECK(marker_dim_opacity(kMarkerDimAfter + kMarkerFade / 2) < marker_dim_opacity(kMarkerDimAfter));
  CHECK(marker_dim_opacity(kMarkerDimAfter + kMarkerFade) == kMarkerDimOpacity);
  CHECK(marker_dim_opacity(kMarkerDimAfter + 3600s) == kMarkerDimOpacity);
  // About 40%: visible, not loud.
  CHECK(kMarkerDimOpacity > 64);
  CHECK(kMarkerDimOpacity < 160);
  // One step per ninth of the fade, each dimmer than the last and none of them
  // the rest yet; the rest is the value after the last step, as the words'
  // crossfade's next frame is the ring alone.
  int last = 256;
  for (int step = 0; step < couchdogs::kMarkerFadeSteps; ++step) {
    const auto opacity =
        marker_dim_opacity(kMarkerDimAfter + kMarkerFade / couchdogs::kMarkerFadeSteps * step);
    CHECK(opacity < last);
    last = opacity;
  }
  CHECK(last > kMarkerDimOpacity);
  // A wait of none and a fade of none are the resting ring at once.
  CHECK(marker_dim_opacity(1ms, 0ms, 0ms) == kMarkerDimOpacity);
  CHECK(marker_dim_opacity(kMarkerDimAfter, kMarkerDimAfter, 0ms) == kMarkerDimOpacity);
}

TEST_CASE("a dimmed badge blends less of the ring into the picture", "[marker]") {
  couchdogs::Marker marker(couchdogs::marker_art());
  // A point on the ring itself, right of its hole and inside the badge.
  const int x = 66;
  const int y = 65;
  const auto away = [](const TestFrame &frame, int px, int py) {
    int sum = 0;
    for (int c = 0; c < 3; ++c) {
      sum += std::abs(static_cast<int>(frame.at(px, py)[c]) - 0x20);
    }
    return sum;
  };
  TestFrame full(320, 1080);
  marker.draw(full.pixels, full.width, full.height, full.stride, couchdogs::MarkerState::badge);
  TestFrame resting(320, 1080);
  marker.draw(resting.pixels, resting.width, resting.height, resting.stride,
              couchdogs::MarkerState::badge, -1, -1, couchdogs::kMarkerDimOpacity);
  REQUIRE(away(full, x, y) > 0);
  CHECK(away(resting, x, y) > 0); // still there, just quieter
  CHECK(away(full, x, y) > away(resting, x, y));
  // A hold is drawn at full opacity whatever the ring was resting at.
  TestFrame hold(320, 1080);
  marker.draw(hold.pixels, hold.width, hold.height, hold.stride,
              couchdogs::MarkerState::badge, couchdogs::kLeaveFrames - 1);
  TestFrame hold_dim(320, 1080);
  marker.draw(hold_dim.pixels, hold_dim.width, hold_dim.height, hold_dim.stride,
              couchdogs::MarkerState::badge, couchdogs::kLeaveFrames - 1, -1, 255);
  CHECK(hold.pixels == hold_dim.pixels);
}

TEST_CASE("the baked art is the logo block's pills, ring and hold frames", "[marker]") {
  // Drawn from the screen's corner (pill.py): the words pill is the shell's
  // logo block exactly (ends 108 px down at 1080p, 68vh = 735 wide, whatever
  // the words), the badge a small 48 px ring centred in the block's space left
  // of the dog mark (owner, 2026-11-21: it was 72).
  const auto &art = couchdogs::marker_art();
  CHECK(art.on_tv.width == 735);
  CHECK(art.on_tv.height == 108);
  CHECK(art.on_screen.height == 108);
  CHECK(art.on_screen.width == art.on_tv.width);
  CHECK(art.badge.width == 82);
  CHECK(art.badge.height == 89);
  // The touch menu's words are the same block, and its badge the same circle
  // (ADR 0048): three orange bars fill its middle where the ring's hole is.
  CHECK(art.menu_words.width == art.on_tv.width);
  CHECK(art.menu_words.height == art.on_tv.height);
  CHECK(art.menu_badge.width == art.badge.width);
  CHECK(art.menu_badge.height == art.badge.height);
  // The bottom bar's middle row (the bars are about 3.5 px at 37 px, so their
  // edges blend into the fill): orange, give or take the anti-aliasing.
  const auto *bar = art.menu_badge.row(70) + 57 * 4;  // BGRA
  CHECK(bar[0] >= 60);
  CHECK(bar[0] <= 85);
  CHECK(bar[1] >= 105);
  CHECK(bar[1] <= 130);
  CHECK(bar[2] >= 230);
  CHECK(bar[3] == 255);
  // One frame per step of a hold, the first the badge itself.
  REQUIRE(art.leave.size() == static_cast<std::size_t>(couchdogs::kLeaveFrames));
  CHECK(art.leave.front().width == art.badge.width);
  CHECK(art.leave.back().width > art.leave.front().width);

  // The pill's bottom edge is the focus orange, opaque.
  const auto *border = art.on_tv.row(107) + 300 * 4;
  CHECK(border[0] == 73);
  CHECK(border[1] == 119);
  CHECK(border[2] == 252);
  CHECK(border[3] == 255);
  // Nothing above the block.
  CHECK(art.on_tv.row(10)[300 * 4 + 3] == 0);

  // Its background is the charcoal, opaque so the logo under it never shows
  // through: B 24, G 19, R 18 in BGRA, sampled left of the glyph.
  const auto *background = art.on_tv.row(30) + 10 * 4;
  CHECK(background[0] == 24);
  CHECK(background[1] == 19);
  CHECK(background[2] == 18);
  CHECK(background[3] == 255);
  // The words are the warm white, right of the block's left space.
  bool words = false;
  for (int y = 30; y < 100 && !words; ++y) {
    for (int x = 115; x < art.on_tv.width - 40; ++x) {
      const auto *pixel = art.on_tv.row(y) + x * 4;
      if (pixel[3] == 255 && pixel[0] > 230 && pixel[1] > 230 && pixel[2] > 230) {
        words = true;
        break;
      }
    }
  }
  CHECK(words);

  // The badge is a circle centred at (57.6, 64.8): its middle row meets the
  // border at x 34 and its hole is the opaque charcoal.
  const auto *edge = art.badge.row(65) + 34 * 4;
  CHECK(edge[2] > 240);
  CHECK(edge[3] == 255);
  CHECK(art.badge.row(65)[10 * 4 + 3] == 0);
  const auto *hole = art.badge.row(65) + 57 * 4;
  CHECK(hole[2] == 18);
  CHECK(hole[3] == 255);
}

TEST_CASE("the marker draws from the corner and scales with the frame", "[marker]") {
  couchdogs::Marker marker(couchdogs::marker_art());
  const std::array<std::uint8_t, 4> fill{0x20, 0x20, 0x20, 0x20};

  // 1080p: the art at its drawn size, the block from 21.6 to 108 px down.
  TestFrame full(800, 1080);
  marker.draw(full.pixels, full.width, full.height, full.stride, couchdogs::MarkerState::on_tv);
  CHECK(full.at(300, 12) == fill);
  CHECK(full.at(300, 110) == fill);
  CHECK(full.at(300, 64)[3] == 0x20); // inside the pill: blended, X kept
  CHECK(full.at(300, 64) != fill);
  CHECK(full.at(2, 64) != fill); // the block touches the screen's left edge

  // 720p: two thirds of everything, so the pill still covers the logo block.
  // Checked down one column of the flat-topped pill. The art's edge has a
  // near-clear antialias row above the border that scaling spreads one row
  // further, so a change of a few levels does not count as the pill.
  TestFrame small(600, 720);
  marker.draw(small.pixels, small.width, small.height, small.stride, couchdogs::MarkerState::on_tv);
  const auto visible = [&](int y) {
    const auto pixel = small.at(200, y);
    return std::ranges::any_of(std::array{0, 1, 2, 3},
                               [&](int c) { return std::abs(pixel[c] - fill[c]) > 8; });
  };
  int first = -1;
  int last = -1;
  for (int y = 0; y < small.height; ++y) {
    if (visible(y)) {
      if (first < 0) {
        first = y;
      }
      last = y;
    }
  }
  CHECK(first == Catch::Approx(14).margin(1)); // 21.6 * 720 / 1080
  CHECK(last == 71);                           // 108 * 720 / 1080, the art's own height

  // Nothing for a device on its own screen.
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

// Writes the two states onto a 1080p and a 720p frame, as raw BGRA (the frames'
// own layout), so they can be turned into PNGs and looked at. Hidden, so a plain
// ctest run skips it:
//
//   MARKER_PREVIEW_DIR=$HOME/.tmp/couchdogs/marker-preview server_tests "[.preview]"
TEST_CASE("renders preview frames", "[.preview]") {
  const auto directory = std::getenv("MARKER_PREVIEW_DIR");
  if (directory == nullptr) {
    SUCCEED("MARKER_PREVIEW_DIR is not set");
    return;
  }
  std::filesystem::create_directories(directory);
  couchdogs::Marker marker(couchdogs::marker_art());

  for (const auto &[height, state, name] :
       {std::tuple{1080, couchdogs::MarkerState::on_tv, "pill-on-tv-1920x1080"},
        std::tuple{1080, couchdogs::MarkerState::on_screen, "pill-on-screen-1920x1080"},
        std::tuple{1080, couchdogs::MarkerState::badge, "badge-1920x1080"},
        std::tuple{720, couchdogs::MarkerState::on_tv, "pill-on-tv-1280x720"},
        std::tuple{720, couchdogs::MarkerState::badge, "badge-1280x720"}}) {
    const int width = height * 16 / 9;
    TestFrame frame(width, height);
    // A dark picture with a gradient, so the pill's translucency shows.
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
