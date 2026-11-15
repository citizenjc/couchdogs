// Couchdogs' Moonlight server (M6a): its own streaming server, built on Wolf's
// MIT protocol library (third_party/wolf/ORIGIN, ADR 0011) with GStreamer
// dropped and libavcodec encoding instead (ADR 0015).
//
// The server itself is wired up in Tasks 8 to 10. Until then this entry point
// carries the one command that can be checked on a machine with a GPU:
// `selftest-encode`, which runs synthetic frames through the real encoder at a
// fixed rate and prints what it achieved (Task 11 runs it on the host).

#include <algorithm>
#include <chrono>
#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <exception>
#include <memory>
#include <stdexcept>
#include <string>
#include <string_view>
#include <thread>
#include <vector>

#include <charconv>

#include <encoder.hpp>
#include <rtsp.hpp>

namespace {

constexpr std::string_view kUsage =
    "usage: couchdogs-server selftest-encode <hevc|h264> <WxH> <fps> <seconds> [render_node]\n"
    "\n"
    "Encodes synthetic frames at the given rate through the real VAAPI encoder and\n"
    "prints the frame rate it measured. render_node defaults to /dev/dri/renderD128.\n";

bool parse_int(std::string_view text, int &value) {
  const auto [end, error] = std::from_chars(text.data(), text.data() + text.size(), value);
  return error == std::errc{} && end == text.data() + text.size();
}

/// `1920x1080` as width and height.
bool parse_size(std::string_view text, int &width, int &height) {
  const auto cross = text.find('x');
  if (cross == std::string_view::npos) {
    return false;
  }
  return parse_int(text.substr(0, cross), width) && parse_int(text.substr(cross + 1), height);
}

/// Paints the gradient the whole frame starts as, for the columns [from, to):
/// colour varies with the pixel's position, so the encoder has real detail to
/// code (a flat frame would say nothing about its throughput).
void paint_gradient(std::vector<uint8_t> &pixels, int stride, int height, int width, int from, int to) {
  for (int y = 0; y < height; ++y) {
    uint8_t *row = pixels.data() + static_cast<std::size_t>(y) * static_cast<std::size_t>(stride);
    for (int x = from; x < to; ++x) {
      row[x * 4 + 0] = static_cast<uint8_t>(x * 255 / width); // B, in memory first
      row[x * 4 + 1] = static_cast<uint8_t>(y * 255 / height);
      row[x * 4 + 2] = 0x40;
      row[x * 4 + 3] = 0xff;
    }
  }
}

/// A bar of `kBarWidth` columns, moved `step` columns to the right and wrapped,
/// so consecutive frames differ the way a scrolling picture does.
constexpr int kBarWidth = 24;

void paint_bar(std::vector<uint8_t> &pixels, int stride, int height, int width, int left) {
  for (int y = 0; y < height; ++y) {
    uint8_t *row = pixels.data() + static_cast<std::size_t>(y) * static_cast<std::size_t>(stride);
    for (int x = left; x < left + kBarWidth && x < width; ++x) {
      row[x * 4 + 0] = 0xff;
      row[x * 4 + 1] = 0xff;
      row[x * 4 + 2] = 0xff;
    }
  }
}

/// `selftest-encode`: the same VideoEncoder a stream uses, fed synthetic BGRx
/// frames paced at `fps`, so a slow GPU shows up as a low printed fps instead of
/// as a stutter the owner sees on the TV.
int selftest_encode(const std::vector<std::string_view> &args) {
  if (args.size() < 6) {
    std::fputs(std::string(kUsage).c_str(), stderr);
    return 2;
  }
  couchdogs::StreamConfig config;
  const auto codec = args[2];
  if (codec == "hevc") {
    config.codec = couchdogs::Codec::HEVC;
  } else if (codec == "h264") {
    config.codec = couchdogs::Codec::H264;
  } else {
    std::fprintf(stderr, "selftest-encode: %s is neither hevc nor h264\n", std::string(codec).c_str());
    return 2;
  }
  if (!parse_size(args[3], config.width, config.height) || config.width <= 0 || config.height <= 0) {
    std::fprintf(stderr, "selftest-encode: %s is not <W>x<H>\n", std::string(args[3]).c_str());
    return 2;
  }
  int seconds = 0;
  if (!parse_int(args[4], config.fps) || config.fps <= 0 || !parse_int(args[5], seconds) || seconds <= 0) {
    std::fputs("selftest-encode: fps and seconds must be positive numbers\n", stderr);
    return 2;
  }
  // What a 1080p60 Moonlight stream negotiates. The selftest measures the
  // encoder's throughput, not its rate control, so the value only has to be in a
  // realistic range.
  config.bitrate_kbps = 20000;
  config.colorspace = 1; // BT.709
  const std::string render_node = args.size() > 6 ? std::string(args[6]) : "/dev/dri/renderD128";

  const int stride = config.width * 4;
  auto pixels = std::make_shared<std::vector<uint8_t>>(
      static_cast<std::size_t>(stride) * static_cast<std::size_t>(config.height));
  paint_gradient(*pixels, stride, config.height, config.width, 0, config.width);

  couchdogs::Frame frame;
  frame.width = config.width;
  frame.height = config.height;
  frame.stride = stride;
  frame.drm_format = couchdogs::kDrmFormatXrgb8888;
  frame.data = pixels;

  const auto start = std::chrono::steady_clock::now();
  const auto period = std::chrono::duration<double>(1.0 / static_cast<double>(config.fps));
  const auto frames = static_cast<long long>(seconds) * config.fps;

  couchdogs::VideoEncoder encoder(config, render_node);
  std::size_t bytes = 0;
  int previous_bar = -kBarWidth;
  std::size_t units = 0;
  for (long long index = 0; index < frames; ++index) {
    // Erase the old bar by repainting the gradient there, then draw the new one.
    const int bar = static_cast<int>((index * 7) % config.width);
    if (previous_bar >= 0) {
      paint_gradient(*pixels, stride, config.height, config.width, previous_bar,
                     std::min(previous_bar + kBarWidth, config.width));
    }
    paint_bar(*pixels, stride, config.height, config.width, bar);
    previous_bar = bar;

    // The first frame is an IDR; the rest are not, which is what a stream does.
    const auto unit = encoder.encode(frame, index == 0);
    bytes += unit.size();
    units += unit.empty() ? 0 : 1;
    std::this_thread::sleep_until(start + std::chrono::duration_cast<std::chrono::steady_clock::duration>(
                                              period * static_cast<double>(index + 1)));
  }
  const auto elapsed = std::chrono::duration<double>(std::chrono::steady_clock::now() - start).count();

  std::printf("encoded %zu access units (%zu bytes) in %.2f s\n", units, bytes, elapsed);
  std::printf("fps=%.1f\n", static_cast<double>(units) / elapsed);
  return 0;
}

} // namespace

int main(int argc, char **argv) {
  const std::vector<std::string_view> args(argv, argv + argc);
  if (args.size() >= 2 && args[1] == "selftest-encode") {
    try {
      return selftest_encode(args);
    } catch (const std::exception &error) {
      // The message names the libav error, never frame contents: this runs on the
      // owner's host and its output can end up in a log or a bug report.
      std::fprintf(stderr, "couchdogs-server selftest-encode: %s\n", error.what());
      return 1;
    }
  }

  std::puts("couchdogs-server: Couchdogs' Moonlight server.\n"
            "\n"
            "This build has the protocol library, capture, encoders and their tests; the\n"
            "streaming endpoints arrive in the next M6a tasks. On a machine with a GPU:\n"
            "  couchdogs-server selftest-encode hevc 1920x1080 60 10\n"
            "Run the tests with:\n"
            "  docker buildx build --builder couchdogs-builder --target test stack/server");
  return 0;
}
