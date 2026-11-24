// The video encoder in a child process (ADR 0016): what a stream gets when the
// helper works, dies, hangs or cannot open its encoder. The helper is this test
// binary itself (tests/main.cpp runs `fake-encode-helper <mode>`) with a fake
// codec, so the cases need no GPU but cross a real process boundary.

#include <catch2/catch_test_macros.hpp>

#include <chrono>
#include <csignal>
#include <cstdint>
#include <cstdlib>
#include <memory>
#include <string>
#include <thread>
#include <vector>

#include <encode_process.hpp>

using namespace std::chrono_literals;

namespace {

/// The fake helper's codec. Its access unit says what it was given: the IDR
/// flag, the first and last pixel byte and the frame's width, so a case can
/// check the frame crossed the socket whole.
class EchoCodec final : public couchdogs::VideoCodec {
public:
  explicit EchoCodec(std::string mode) : mode_(std::move(mode)) {}

  std::vector<std::uint8_t> encode(const couchdogs::Frame &frame, bool force_idr) override {
    ++calls_;
    if (mode_ == "abort-on-2" && calls_ == 2) {
      std::abort(); // what Mesa does to a VA context on a GPU reset
    }
    if (mode_ == "hang-on-2" && calls_ == 2) {
      std::this_thread::sleep_for(1h);
    }
    if (mode_ == "throw-on-2" && calls_ == 2) {
      throw std::runtime_error("vaEndPicture failed");
    }
    const auto &data = *frame.data;
    return {static_cast<std::uint8_t>(force_idr ? 1 : 0),
            data.empty() ? std::uint8_t{0} : data.front(),
            data.empty() ? std::uint8_t{0} : data.back(),
            static_cast<std::uint8_t>(frame.width & 0xff)};
  }

private:
  std::string mode_;
  int calls_ = 0;
};

std::vector<std::string> helper(const std::string &mode) {
  return {"/proc/self/exe", "fake-encode-helper", mode};
}

couchdogs::StreamConfig config() {
  couchdogs::StreamConfig config;
  config.width = 1920;
  config.height = 1080;
  config.fps = 60;
  config.bitrate_kbps = 20000;
  return config;
}

couchdogs::Frame frame(int width, int height, std::uint8_t first, std::uint8_t last) {
  couchdogs::Frame frame;
  frame.width = width;
  frame.height = height;
  frame.stride = width * 4;
  frame.drm_format = couchdogs::kDrmFormatXrgb8888;
  frame.data = std::make_shared<std::vector<std::uint8_t>>(static_cast<std::size_t>(width) * height * 4, 0x55);
  frame.data->front() = first;
  frame.data->back() = last;
  return frame;
}

bool alive(int pid) { return ::kill(pid, 0) == 0; }

/// An aborting helper may still be writing its core dump when the encoder stops
/// waiting and leaves it to a reaper thread, so allow a few seconds.
bool gone_soon(int pid) {
  const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(5);
  while (alive(pid) && std::chrono::steady_clock::now() < deadline) {
    std::this_thread::sleep_for(std::chrono::milliseconds(20));
  }
  return !alive(pid);
}

} // namespace

namespace fake {

/// tests/main.cpp's `fake-encode-helper <mode>`.
int run_fake_encode_helper(const std::string &mode) {
  return couchdogs::run_encode_helper(couchdogs::kEncodeHelperFd,
                                      [mode](const couchdogs::StreamConfig &config, const std::string &node,
                                              couchdogs::GpuBackend backend) {
                                        if (mode == "fail-open") {
                                          throw std::runtime_error("cannot open " + node);
                                        }
                                        // The backend rides in its own hello field: "expect-nvenc" helpers only open
                                        // for NVENC, every other mode for VAAPI.
                                        const auto expected = mode == "expect-nvenc" ? couchdogs::GpuBackend::Nvenc
                                                                                     : couchdogs::GpuBackend::Vaapi;
                                        if (backend != expected) {
                                          throw std::runtime_error("the backend did not arrive");
                                        }
                                        if (config.width != 1920 || node != "/dev/dri/renderD128") {
                                          throw std::runtime_error("the config did not arrive");
                                        }
                                        return std::unique_ptr<couchdogs::VideoCodec>(
                                            std::make_unique<EchoCodec>(mode));
                                      });
}

} // namespace fake

TEST_CASE("a helper encodes whole 1080p frames across the process boundary", "[encode_process]") {
  couchdogs::ProcessVideoEncoder encoder(config(), "/dev/dri/renderD128", couchdogs::GpuBackend::Vaapi, helper("echo"));
  CHECK(encoder.encode(frame(1920, 1080, 7, 9), true) == std::vector<std::uint8_t>{1, 7, 9, 1920 & 0xff});
  CHECK(encoder.encode(frame(1920, 1080, 3, 4), false) == std::vector<std::uint8_t>{0, 3, 4, 1920 & 0xff});
  // A screen resized under the stream sends another size; the helper takes it.
  CHECK(encoder.encode(frame(1280, 720, 5, 6), false) == std::vector<std::uint8_t>{0, 5, 6, 1280 & 0xff});
}

TEST_CASE("a helper that cannot open its encoder fails the constructor", "[encode_process]") {
  try {
    couchdogs::ProcessVideoEncoder encoder(config(), "/dev/dri/renderD128", couchdogs::GpuBackend::Vaapi, helper("fail-open"));
    FAIL("the constructor should have thrown");
  } catch (const couchdogs::EncoderLost &error) {
    CHECK(std::string(error.what()).find("cannot open /dev/dri/renderD128") != std::string::npos);
  }
}

TEST_CASE("a helper that aborts costs the encoder, not the server", "[encode_process]") {
  couchdogs::ProcessVideoEncoder encoder(config(), "/dev/dri/renderD128", couchdogs::GpuBackend::Vaapi, helper("abort-on-2"));
  const auto pid = encoder.pid();
  REQUIRE(encoder.encode(frame(64, 64, 1, 2), true).size() == 4);
  CHECK_THROWS_AS(encoder.encode(frame(64, 64, 1, 2), false), couchdogs::EncoderLost);
  // Spent and reaped: no zombie left behind, and later calls keep failing.
  CHECK(gone_soon(pid));
  CHECK_THROWS_AS(encoder.encode(frame(64, 64, 1, 2), false), couchdogs::EncoderLost);

  // A new one works: what the stream does next.
  couchdogs::ProcessVideoEncoder again(config(), "/dev/dri/renderD128", couchdogs::GpuBackend::Vaapi, helper("abort-on-2"));
  CHECK(again.encode(frame(64, 64, 1, 2), true).size() == 4);
}

TEST_CASE("a helper that hangs is killed after the frame timeout", "[encode_process]") {
  couchdogs::EncodeTimeouts timeouts;
  timeouts.frame = 300ms;
  couchdogs::ProcessVideoEncoder encoder(config(), "/dev/dri/renderD128", couchdogs::GpuBackend::Vaapi, helper("hang-on-2"), timeouts);
  const auto pid = encoder.pid();
  REQUIRE(encoder.encode(frame(64, 64, 1, 2), true).size() == 4);
  const auto start = std::chrono::steady_clock::now();
  CHECK_THROWS_AS(encoder.encode(frame(64, 64, 1, 2), false), couchdogs::EncoderLost);
  CHECK(std::chrono::steady_clock::now() - start < 3s);
  CHECK_FALSE(alive(pid));
}

TEST_CASE("an encoder error in the helper reaches the stream with its message", "[encode_process]") {
  couchdogs::ProcessVideoEncoder encoder(config(), "/dev/dri/renderD128", couchdogs::GpuBackend::Vaapi, helper("throw-on-2"));
  REQUIRE(encoder.encode(frame(64, 64, 1, 2), true).size() == 4);
  try {
    (void)encoder.encode(frame(64, 64, 1, 2), false);
    FAIL("encode should have thrown");
  } catch (const couchdogs::EncoderLost &error) {
    CHECK(std::string(error.what()).find("vaEndPicture failed") != std::string::npos);
  }
}

TEST_CASE("destroying the encoder ends its helper", "[encode_process]") {
  int pid = 0;
  {
    couchdogs::ProcessVideoEncoder encoder(config(), "/dev/dri/renderD128", couchdogs::GpuBackend::Vaapi, helper("echo"));
    pid = encoder.pid();
    REQUIRE(alive(pid));
  }
  CHECK_FALSE(alive(pid));
}

TEST_CASE("the GPU backend reaches the helper in its own hello field", "[encode_process]") {
  // The helper only opens when it receives NVENC; the render node is untouched.
  couchdogs::ProcessVideoEncoder nvenc(config(), "/dev/dri/renderD128", couchdogs::GpuBackend::Nvenc,
                                       helper("expect-nvenc"));
  CHECK(nvenc.encode(frame(1920, 1080, 7, 9), true) == std::vector<std::uint8_t>{1, 7, 9, 1920 & 0xff});
  // The default stays VAAPI, which is what every other case relies on.
  CHECK_THROWS_AS(couchdogs::ProcessVideoEncoder(config(), "/dev/dri/renderD128", couchdogs::GpuBackend::Vaapi,
                                                 helper("expect-nvenc")),
                  couchdogs::EncoderLost);
}
