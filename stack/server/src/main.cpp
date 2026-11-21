// Couchdogs' Moonlight server (M6a): its own streaming server, built on Wolf's
// MIT protocol library (third_party/wolf/ORIGIN, ADR 0011) with GStreamer
// dropped and libavcodec encoding instead (ADR 0015).
//
// `serve` is the server: the Moonlight HTTP(S) endpoints, RTSP, the control
// channel (remote pads, encrypted input, IDR requests, Task 9) and the streams
// whose screens come from the runner (Tasks 3 to 8). `selftest-encode` is the one
// command that can be checked on a machine with a GPU.

#include <algorithm>
#include <atomic>
#include <chrono>
#include <csignal>
#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <exception>
#include <filesystem>
#include <format>
#include <memory>
#include <optional>
#include <pthread.h>
#include <stdexcept>
#include <string>
#include <string_view>
#include <thread>
#include <vector>

#include <charconv>

#include <capture.hpp>
#include <encode_process.hpp>
#include <encoder.hpp>
#include <control.hpp>
#include <helpers/logger.hpp>
#include <http.hpp>
#include <mdns_cpp/logger.hpp>
#include <mdns_cpp/mdns.hpp>
#include <input_client.hpp>
#include <padd_client.hpp>
#include <pair_socket.hpp>
#include <rtsp.hpp>
#include <runner_client.hpp>
#include <session_manager.hpp>
#include <state.hpp>
#include <stream.hpp>

namespace {

constexpr std::string_view kUsage =
    "usage: couchdogs-server serve\n"
    "       couchdogs-server selftest-encode <hevc|h264> <WxH> <fps> <seconds> [render_node] [source WxH]\n"
    "       couchdogs-server selftest-capture <pipewire socket> <WxH> <seconds>\n"
    "\n"
    "serve runs the Moonlight server: HTTP(S), RTSP, the control channel on\n"
    "BASE_PORT + 10 and the streams whose screens come from the runner. It reads\n"
    "BASE_PORT (47989), STATE_DIR (/var/lib/couchdogs-server), RUNNER_URL\n"
    "(http://127.0.0.1:8980), RENDER_NODE (/dev/dri/renderD128), GPU_VENDOR\n"
    "(empty, amd or intel encode with VAAPI; nvidia with NVENC), PADD_SOCKET_DIR\n"
    "(/run/couchdogs-padd) and PAIR_SOCKET_DIR (/run/couchdogs-pair) from the\n"
    "environment, and stops every stream on SIGTERM without stopping the screens.\n"
    "\n"
    "selftest-encode encodes synthetic frames at the given rate through the real\n"
    "VAAPI encoder, or NVENC when GPU_VENDOR=nvidia (in its helper process, as a\n"
    "stream does) and prints the frame rate it measured. render_node defaults to\n"
    "/dev/dri/renderD128 and is unused for NVENC. source WxH is the size of the\n"
    "frames fed in (default: the stream's size), so a device watching a bigger\n"
    "screen can be measured: 3840x2160 into a 1920x1080 stream.\n"
    "\n"
    "selftest-capture captures a screen's Gamescope node from the PipeWire socket\n"
    "given, asking for frames no bigger than WxH as a stream of that size does,\n"
    "and prints every frame size it got, Gamescope's scale and the frame count.\n";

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

/// The environment value `name`, or `fallback` when it is unset or empty.
std::string env_value(const char *name, const char *fallback) {
  const char *value = std::getenv(name);
  return value != nullptr && *value != '\0' ? std::string(value) : std::string(fallback);
}

/// A whole port number, so a typo in BASE_PORT is an error at start instead of a
/// server that never listens.
int env_port(const char *name, int fallback) {
  const char *value = std::getenv(name);
  if (value == nullptr || *value == '\0') {
    return fallback;
  }
  const std::string_view text(value);
  int port = 0;
  const auto [end, error] = std::from_chars(text.data(), text.data() + text.size(), port);
  if (error != std::errc{} || end != text.data() + text.size() || port <= 0 || port > 65535) {
    throw std::runtime_error(std::format("{} must be a port number, not {}", name, text));
  }
  return port;
}

/// `serve`: the server on the ports Wolf uses, with the runner on the compose
/// network providing a screen per device. Blocks until SIGTERM or SIGINT, then
/// stops every stream (the screens and their apps stay up) and exits 0.
int serve() {
  // Signals have to be blocked before the first thread exists: every thread
  // inherits the mask, and the one watcher below takes them through sigwait.
  // Handling them in a signal handler would not be signal-safe (stop() joins
  // threads), and stopping the streams is exactly what an orderly exit needs.
  sigset_t signals;
  sigemptyset(&signals);
  sigaddset(&signals, SIGTERM);
  sigaddset(&signals, SIGINT);
  if (pthread_sigmask(SIG_BLOCK, &signals, nullptr) != 0) {
    throw std::runtime_error("cannot block SIGTERM and SIGINT");
  }

  const auto base_port = env_port("BASE_PORT", 47989);
  const std::filesystem::path state_dir = env_value("STATE_DIR", "/var/lib/couchdogs-server");
  const auto runner_url = env_value("RUNNER_URL", "http://127.0.0.1:8980");
  const auto render_node = env_value("RENDER_NODE", "/dev/dri/renderD128");
  // NVIDIA (ADR 0023): NVENC instead of VAAPI. Unset, amd and intel keep VAAPI.
  const auto backend = couchdogs::gpu_backend_from(env_value("GPU_VENDOR", ""));

  auto state = couchdogs::load_state(state_dir);
  couchdogs::HttpRunnerClient runner(runner_url);

  couchdogs::SessionManager::Settings sessions_settings;
  sessions_settings.base_port = base_port;
  sessions_settings.render_node = render_node;
  sessions_settings.backend = backend;
  couchdogs::SessionManager sessions(sessions_settings, runner, couchdogs::real_stream_factory());
  sessions.start();

  couchdogs::Rtsp rtsp(base_port,
                       sessions.device_for_ip(),
                       [&sessions](const std::string &device, const couchdogs::StreamConfig &config) {
                         sessions.announce(device, config);
                       });
  rtsp.start();

  // The control channel (Task 9): Moonlight's remote pads and IDR requests on
  // BASE_PORT + 10, the port SETUP advertises. padd's socket lives in the volume
  // the two containers share; a socket that cannot be bound costs remote pads,
  // never the server, because the TV's own pads are padd's business either way.
  couchdogs::PaddClient padd_sink(couchdogs::padd_socket_dir());
  // A hold padd noticed on a device's own pads (ADR 0033): the stream that shows
  // another screen grows its ring into "Leave" itself, from the start and the
  // duration, so no per-frame message travels. Set before start(), as its
  // header asks: the reader thread calls it.
  padd_sink.on_hold([&sessions](const std::string &device, bool down, std::chrono::milliseconds duration) {
    sessions.set_hold(device, down, duration);
  });
  try {
    padd_sink.start();
  } catch (const std::exception &error) {
    logs::log(logs::warning, "[control] no padd socket ({}): remote pads will not reach padd", error.what());
  }
  // A device's mouse, keys and touch (ADR 0028) go to the input daemon beside the
  // PipeWire socket of the screen it watches. One sending socket for every
  // device; without it a device still plays with its pads, it just cannot tap.
  couchdogs::InputClient input_sink;
  try {
    input_sink.start();
  } catch (const std::exception &error) {
    logs::log(logs::warning, "[control] no input socket ({}): remote devices get no mouse, keys or touch",
              error.what());
  }
  couchdogs::Control control(base_port + couchdogs::Control::kPortOffset, sessions, padd_sink, input_sink);
  control.start();

  couchdogs::Http http(state, state_dir, sessions, base_port, base_port - 5);
  http.start();

  // mDNS (as Wolf did): Moonlight lists hosts that announce _nvstream._tcp, so
  // without this a device had to type the host's address. The server runs on the
  // host network, so the announcement reaches the LAN. mdns_cpp's loop waits in
  // select() with no timeout, so stopService() could hang until the next packet:
  // the thread is detached like Wolf's and ends with the process. Its own log
  // lines name every querier's address, so they are dropped. A failure costs
  // discovery only; typing the address still works.
  std::thread([name = state.hostname, base_port] {
    try {
      mdns_cpp::Logger::setLoggerSink([](const std::string &) {});
      mdns_cpp::mDNS mdns;
      mdns.setServiceName("_nvstream._tcp.local.");
      mdns.setServiceHostname(name);
      mdns.setServicePort(static_cast<std::uint16_t>(base_port));
      logs::log(logs::info, "[mdns] announcing {} on the LAN", name);
      mdns.startService(false);
    } catch (const std::exception &error) {
      logs::log(logs::warning, "[mdns] no LAN announcement ({}): devices must add the host by address",
                error.what());
    }
  }).detach();

  // The TV shell's PIN path (M6b, pair_socket.hpp): a socket in the volume the two
  // containers share, because the shell is on the compose bridge and POST /pin is
  // loopback-only. A socket that cannot be bound costs the PIN card, never the
  // server: the TV still streams, and the PIN can still be typed from a shell on
  // the host.
  std::optional<couchdogs::PairSocket> pair_socket;
  try {
    pair_socket.emplace(http.pairing(), couchdogs::pair_socket_dir());
  } catch (const std::exception &error) {
    logs::log(logs::warning, "[http] no pair socket ({}): no home screen can enter a PIN", error.what());
  }

  std::atomic<bool> handled{false};
  std::thread watcher([&] {
    int signal = 0;
    if (sigwait(&signals, &signal) != 0) {
      return;
    }
    handled.store(true, std::memory_order_release);
    logs::log(logs::info, "stopping every stream on signal {}", signal);
    sessions.stop_all();
    // Before the HTTP servers: a PIN in flight would otherwise write its answer
    // to a response whose server is stopping.
    if (pair_socket) {
      pair_socket->stop();
    }
    // After stop_all: the terminations it queued for every client go out here,
    // and the channel's thread ends inside Docker's 10 s.
    control.stop();
    rtsp.stop();
    http.stop();
  });

  http.wait();
  rtsp.wait();
  // If something other than a signal ended the servers, the watcher is still in
  // sigwait: wake it with a signal of its own, so the join below cannot hang. On a
  // thread that already left sigwait this is a harmless ESRCH.
  if (!handled.load(std::memory_order_acquire)) {
    pthread_kill(watcher.native_handle(), SIGTERM);
  }
  watcher.join();

  sessions.stop_all();
  control.stop();
  padd_sink.stop();
  input_sink.stop();
  // Also in the watcher; calling it twice is defined and keeps the path quiet when
  // something other than a signal ended the servers.
  if (pair_socket) {
    pair_socket->stop();
  }
  logs::log(logs::info, "couchdogs-server stopped");
  return 0;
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

/// `selftest-encode`: the same encoder a stream uses, fed synthetic BGRx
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
  const auto backend = couchdogs::gpu_backend_from(env_value("GPU_VENDOR", ""));

  // The frames can be bigger than the stream, as when a device watches a 4K
  // screen: the encoder's scaler shrinks them, and that is part of the cost.
  int source_width = config.width;
  int source_height = config.height;
  if (args.size() > 7 &&
      (!parse_size(args[7], source_width, source_height) || source_width <= 0 || source_height <= 0)) {
    std::fprintf(stderr, "selftest-encode: %s is not <W>x<H>\n", std::string(args[7]).c_str());
    return 2;
  }
  const int stride = source_width * 4;
  auto pixels = std::make_shared<std::vector<uint8_t>>(
      static_cast<std::size_t>(stride) * static_cast<std::size_t>(source_height));
  paint_gradient(*pixels, stride, source_height, source_width, 0, source_width);

  couchdogs::Frame frame;
  frame.width = source_width;
  frame.height = source_height;
  frame.stride = stride;
  frame.drm_format = couchdogs::kDrmFormatXrgb8888;
  frame.data = pixels;

  const auto start = std::chrono::steady_clock::now();
  const auto period = std::chrono::duration<double>(1.0 / static_cast<double>(config.fps));
  const auto frames = static_cast<long long>(seconds) * config.fps;

  // Through the helper process, as a stream encodes (ADR 0016), so the measured
  // rate includes the frame's trip over the socket.
  couchdogs::ProcessVideoEncoder encoder(config, render_node, backend);
  std::size_t bytes = 0;
  int previous_bar = -kBarWidth;
  std::size_t units = 0;
  for (long long index = 0; index < frames; ++index) {
    // Erase the old bar by repainting the gradient there, then draw the new one.
    const int bar = static_cast<int>((index * 7) % source_width);
    if (previous_bar >= 0) {
      paint_gradient(*pixels, stride, source_height, source_width, previous_bar,
                     std::min(previous_bar + kBarWidth, source_width));
    }
    paint_bar(*pixels, stride, source_height, source_width, bar);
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

int selftest_capture(const std::vector<std::string_view> &args) {
  int width = 0;
  int height = 0;
  int seconds = 0;
  if (args.size() != 5 || !parse_size(args[3], width, height) || width <= 0 || height <= 0 ||
      !parse_int(args[4], seconds) || seconds <= 0) {
    std::fputs(std::string(kUsage).c_str(), stderr);
    return 2;
  }
  couchdogs::VideoCapture capture(std::string(args[2]), "gamescope", width, height);
  const auto end = std::chrono::steady_clock::now() + std::chrono::seconds(seconds);
  std::chrono::steady_clock::time_point last{};
  long long frames = 0;
  std::string seen;
  while (std::chrono::steady_clock::now() < end) {
    if (const auto frame = capture.latest(); frame && frame->at != last) {
      last = frame->at;
      ++frames;
      const auto size = std::format("{}x{} scale {:.3f}", frame->width, frame->height, frame->scale);
      if (!seen.ends_with(size)) {
        // Each size once, in order: Gamescope's first frames can be the screen's
        // own size until it has read the request.
        std::printf("frame %lld: %s\n", frames, size.c_str());
        seen += "|" + size;
      }
    }
    std::this_thread::sleep_for(std::chrono::milliseconds(2));
  }
  std::printf("frames=%lld in %d s\n", frames, seconds);
  return 0;
}

} // namespace

int main(int argc, char **argv) {
  const std::vector<std::string_view> args(argv, argv + argc);
  if (args.size() >= 2 && args[1] == "serve") {
    try {
      return serve();
    } catch (const std::exception &error) {
      std::fprintf(stderr, "couchdogs-server serve: %s\n", error.what());
      return 1;
    }
  }
  if (args.size() == 2 && args[1] == "encode-helper") {
    // The child a stream's ProcessVideoEncoder starts (ADR 0016): the real VAAPI
    // encoder, on the socket the parent left on fd 3. Not for people.
    return couchdogs::run_encode_helper(couchdogs::kEncodeHelperFd,
                                        [](const couchdogs::StreamConfig &config, const std::string &node,
                                           couchdogs::GpuBackend backend) {
                                          return std::unique_ptr<couchdogs::VideoCodec>(
                                              std::make_unique<couchdogs::VideoEncoder>(config, node, backend));
                                        });
  }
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

  if (args.size() >= 2 && args[1] == "selftest-capture") {
    try {
      return selftest_capture(args);
    } catch (const std::exception &error) {
      std::fprintf(stderr, "couchdogs-server selftest-capture: %s\n", error.what());
      return 1;
    }
  }

  std::fputs(std::string(kUsage).c_str(), stderr);
  return 2;
}
