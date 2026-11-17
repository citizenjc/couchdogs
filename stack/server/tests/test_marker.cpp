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

TEST_CASE("the marker shows the pill, then the glyph, then nothing", "[marker]") {
  CHECK(couchdogs::marker_state(false, 0ms) == couchdogs::MarkerState::none);
  CHECK(couchdogs::marker_state(true, 0ms) == couchdogs::MarkerState::pill);
  CHECK(couchdogs::marker_state(true, 4999ms) == couchdogs::MarkerState::pill);
  CHECK(couchdogs::marker_state(true, 5000ms) == couchdogs::MarkerState::glyph);
  CHECK(couchdogs::marker_state(true, 3600s) == couchdogs::MarkerState::glyph);
  // The five seconds are the stream's setting, so a test does not wait for them.
  CHECK(couchdogs::marker_state(true, 200ms, 150ms) == couchdogs::MarkerState::glyph);
  CHECK(couchdogs::marker_state(true, 100ms, 150ms) == couchdogs::MarkerState::pill);
}

TEST_CASE("the baked art is the mockup's pill and glyph", "[marker]") {
  const auto &art = couchdogs::marker_art();
  CHECK(art.pill.width == 288);
  CHECK(art.pill.height == 72);
  CHECK(art.glyph.width == 72);
  CHECK(art.glyph.height == 72);

  // The pill's left edge at mid height is the focus orange, opaque.
  const auto *border = art.pill.row(36);
  CHECK(border[0] == 73);
  CHECK(border[1] == 119);
  CHECK(border[2] == 252);
  CHECK(border[3] == 255);

  // Its background is rgba(18, 19, 24, 0.85), which is B 24, G 19, R 18 in BGRA:
  // sampled between the glyph and the words. A unit off is the downscale's.
  const auto *background = art.pill.row(8) + 70 * 4;
  CHECK(background[0] == Catch::Approx(24).margin(2));
  CHECK(background[1] == Catch::Approx(19).margin(2));
  CHECK(background[2] == Catch::Approx(18).margin(2));
  CHECK(background[3] == Catch::Approx(217).margin(3));
  // The words are the warm white, so the pill really carries its text.
  bool words = false;
  for (int y = 20; y < 52 && !words; ++y) {
    for (int x = 80; x < art.pill.width - 20; ++x) {
      const auto *pixel = art.pill.row(y) + x * 4;
      if (pixel[3] == 255 && pixel[0] > 230 && pixel[1] > 230 && pixel[2] > 230) {
        words = true;
        break;
      }
    }
  }
  CHECK(words);

  // The glyph-only pill is a circle: 72 wide, and its middle row is art.
  const auto *middle = art.glyph.row(36);
  CHECK(middle[0] == 73);
  CHECK(middle[3] == 255);
}

TEST_CASE("the marker draws at the mockup's margin and scales with the frame", "[marker]") {
  couchdogs::Marker marker(couchdogs::marker_art());

  // 1080p: the art at its drawn size, 12 px in from the top left corner.
  TestFrame full(320, 1080);
  marker.draw(full.pixels, full.width, full.height, full.stride, couchdogs::MarkerState::pill);
  CHECK(full.at(11, 11) == std::array<std::uint8_t, 4>{0x20, 0x20, 0x20, 0x20});
  CHECK(full.at(12 + 40, 12 + 36)[3] == 0x20); // inside the pill: blended, X kept
  CHECK(full.at(12 + 40, 12 + 36) != std::array<std::uint8_t, 4>{0x20, 0x20, 0x20, 0x20});

  // 720p: two thirds of the size and of the margin, so the pill still reads the
  // same against the picture. Checked on the pill, whose flat top makes its
  // extent a clean measurement (the glyph alone is a circle).
  TestFrame small(200, 720);
  marker.draw(small.pixels, small.width, small.height, small.stride, couchdogs::MarkerState::pill);
  int first = -1;
  int last = -1;
  for (int y = 0; y < small.height; ++y) {
    // x = 48 is past the rounded left cap (a semicircle of radius 24 at x = 8).
    if (small.at(48, y) != std::array<std::uint8_t, 4>{0x20, 0x20, 0x20, 0x20}) {
      if (first < 0) {
        first = y;
      }
      last = y;
    }
  }
  CHECK(first == 8);             // 12 * 720 / 1080
  CHECK(last - first + 1 == 48); // 72 * 720 / 1080, the art's own height

  // Nothing for a device on its own screen.
  TestFrame untouched(64, 64);
  marker.draw(untouched.pixels, untouched.width, untouched.height, untouched.stride,
              couchdogs::MarkerState::none);
  CHECK(untouched.pixels == TestFrame(64, 64).pixels);
}

TEST_CASE("a PNG that is not one is refused", "[marker]") {
  const std::array<std::uint8_t, 12> junk{0x89, 'P', 'N', 'G', 0x0d, 0x0a, 0x1a, 0x0a, 1, 2, 3, 4};
  CHECK_THROWS_AS(couchdogs::decode_png_bgra(junk), std::runtime_error);
}

// Writes the two states onto a 1080p and a 720p frame, as raw BGRA (the frames'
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
       {std::tuple{1080, couchdogs::MarkerState::pill, "pill-1920x1080"},
        std::tuple{1080, couchdogs::MarkerState::glyph, "glyph-1920x1080"},
        std::tuple{720, couchdogs::MarkerState::pill, "pill-1280x720"},
        std::tuple{720, couchdogs::MarkerState::glyph, "glyph-1280x720"}}) {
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
}
