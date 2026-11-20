// Fakes for the stream layer (M6a Task 8): a screen that has frames without a
// PipeWire daemon, and encoders without a GPU, so the session and stream tests
// run the real threads and real UDP sockets with no device behind them.
//
// Ours, not copied: Wolf's tests ran GStreamer pipelines against a real PipeWire
// server (ADR 0015 removes GStreamer), so there is no upstream fake to port.

#pragma once

#include <algorithm>
#include <array>
#include <atomic>
#include <chrono>
#include <cstddef>
#include <cstdint>
#include <memory>
#include <stdexcept>
#include <mutex>
#include <optional>
#include <span>
#include <string>
#include <thread>
#include <utility>
#include <vector>

#include <boost/asio.hpp>
#include <poll.h>

#include <capture.hpp>
#include <encoder.hpp>
#include <stream.hpp>

namespace fake {

/// One BGRx frame filled with `mark`: small enough for a packetizer test, a real
/// size for the encoder settings the stream would compute. A marker case asks
/// for a bigger frame, since the marker is drawn at a share of the frame's height
/// (marker.hpp).
inline couchdogs::Frame frame(std::uint8_t mark = 0x20, int width = 64, int height = 64) {
  couchdogs::Frame frame;
  frame.width = width;
  frame.height = height;
  frame.stride = frame.width * 4;
  frame.drm_format = couchdogs::kDrmFormatXrgb8888;
  frame.data = std::make_shared<std::vector<std::uint8_t>>(
      static_cast<std::size_t>(frame.stride) * static_cast<std::size_t>(frame.height), mark);
  frame.at = std::chrono::steady_clock::now();
  return frame;
}

/// A frame a fake encoder was handed. The stream never writes a buffer it has
/// given to the encoder (capture.hpp, stream.hpp), so this holds the pointer
/// rather than a copy and a case can look at the pixels the encoder saw.
struct Snapshot {
  int width = 0;
  int height = 0;
  int stride = 0;
  std::shared_ptr<const std::vector<std::uint8_t>> data;

  std::array<std::uint8_t, 4> pixel(int x, int y) const {
    std::array<std::uint8_t, 4> bgra{};
    const auto offset = static_cast<std::size_t>(y) * static_cast<std::size_t>(stride) +
                        static_cast<std::size_t>(x) * 4;
    if (x < 0 || y < 0 || x >= width || y >= height || !data || offset + 4 > data->size()) {
      throw std::out_of_range("no such pixel in the encoded frame");
    }
    std::copy_n(data->begin() + static_cast<std::ptrdiff_t>(offset), 4, bgra.begin());
    return bgra;
  }
};

/// What a fake encoder was asked to do, readable while the stream's own thread
/// writes it.
struct EncodeLog {
  void add(bool force_idr) {
    std::lock_guard lock(mutex_);
    idr_flags_.push_back(force_idr);
  }

  /// `force_idr` for the frame's encode, plus the picture itself.
  void add(bool force_idr, const couchdogs::Frame &picture) {
    std::lock_guard lock(mutex_);
    idr_flags_.push_back(force_idr);
    pictures_.push_back({picture.width, picture.height, picture.stride, picture.data});
  }

  int calls() const {
    std::lock_guard lock(mutex_);
    return static_cast<int>(idr_flags_.size());
  }

  /// The `call`th frame the encoder was handed (negative counts from the newest);
  /// nothing when that call was not a video frame or has not happened yet.
  std::optional<Snapshot> picture(int call = -1) const {
    std::lock_guard lock(mutex_);
    const auto index = call < 0 ? static_cast<int>(pictures_.size()) + call : call;
    if (index < 0 || index >= static_cast<int>(pictures_.size())) {
      return std::nullopt;
    }
    return pictures_[static_cast<std::size_t>(index)];
  }

  /// Whether the first frame was asked for as an IDR, which is what a client's
  /// decoder needs to start.
  bool first_force_idr() const {
    std::lock_guard lock(mutex_);
    return !idr_flags_.empty() && idr_flags_.front();
  }

  /// Waits until at least `count` frames were encoded, so a case never sleeps for
  /// a fixed time to let the thread catch up. False when the deadline passed.
  bool wait_for_calls(int count, std::chrono::milliseconds timeout) const {
    const auto deadline = std::chrono::steady_clock::now() + timeout;
    while (std::chrono::steady_clock::now() < deadline) {
      if (calls() >= count) {
        return true;
      }
      std::this_thread::sleep_for(std::chrono::milliseconds(1));
    }
    return calls() >= count;
  }

  /// Waits until an encode call at or after `call` was asked for an IDR: how the
  /// control channel's IDR request (Task 9) shows up in the stream. False when
  /// the deadline passed.
  bool wait_for_idr_after(int call, std::chrono::milliseconds timeout) const {
    const auto deadline = std::chrono::steady_clock::now() + timeout;
    while (std::chrono::steady_clock::now() < deadline) {
      if (idr_after(call)) {
        return true;
      }
      std::this_thread::sleep_for(std::chrono::milliseconds(1));
    }
    return idr_after(call);
  }

private:
  bool idr_after(int call) const {
    std::lock_guard lock(mutex_);
    for (int index = call; index < static_cast<int>(idr_flags_.size()); ++index) {
      if (idr_flags_[static_cast<std::size_t>(index)]) {
        return true;
      }
    }
    return false;
  }

  mutable std::mutex mutex_;
  std::vector<bool> idr_flags_;
  std::vector<Snapshot> pictures_;
};

/// A capture with no PipeWire daemon: the newest published frame, forever, until
/// a case says its screen went away (`lost`).
class FakeFrameSource final : public couchdogs::FrameSource {
public:
  FakeFrameSource(std::shared_ptr<std::atomic<int>> latest_calls,
                  std::uint8_t mark,
                  std::shared_ptr<std::atomic<bool>> lost = std::make_shared<std::atomic<bool>>(false),
                  int width = 64,
                  int height = 64,
                  float scale = 1.0f)
      : latest_calls_(std::move(latest_calls)), frame_(frame(mark, width, height)), lost_(std::move(lost)) {
    frame_.scale = scale;
  }

  std::optional<couchdogs::Frame> latest() override {
    latest_calls_->fetch_add(1);
    return frame_;
  }

  bool lost() const override { return lost_->load(); }

private:
  std::shared_ptr<std::atomic<int>> latest_calls_;
  couchdogs::Frame frame_;
  std::shared_ptr<std::atomic<bool>> lost_;
};

/// Silence per read, with the 5 ms a real capture waits for a chunk:
/// chunk: the audio worker must not spin when a case pings it.
class FakeAudioSource final : public couchdogs::AudioSource {
public:
  explicit FakeAudioSource(std::shared_ptr<std::atomic<bool>> lost = std::make_shared<std::atomic<bool>>(false))
      : lost_(std::move(lost)) {}

  bool lost() const override { return lost_->load(); }

  bool read(std::span<std::int16_t> out, std::chrono::milliseconds /*timeout*/) override {
    std::this_thread::sleep_for(std::chrono::milliseconds(5));
    std::fill(out.begin(), out.end(), std::int16_t{0});
    return true;
  }

private:
  std::shared_ptr<std::atomic<bool>> lost_;
};

/// An encoder that answers with a fixed access unit and records what it was
/// asked, so no GPU is involved.
class FakeVideoCodec final : public couchdogs::VideoCodec {
public:
  FakeVideoCodec(std::shared_ptr<EncodeLog> log,
                 std::shared_ptr<std::atomic<int>> fail = std::make_shared<std::atomic<int>>(0))
      : log_(std::move(log)), fail_(std::move(fail)) {}

  /// Throws while `fail` is above zero, counting it down: an encoder helper that
  /// died on a GPU reset.
  std::vector<std::uint8_t> encode(const couchdogs::Frame &picture, bool force_idr) override {
    if (fail_->load() > 0) {
      fail_->fetch_sub(1);
      throw std::runtime_error("the encoder helper exited");
    }
    log_->add(force_idr, picture);
    return std::vector<std::uint8_t>(64, 0x42);
  }

private:
  std::shared_ptr<EncodeLog> log_;
  std::shared_ptr<std::atomic<int>> fail_;
};

class FakeAudioCodec final : public couchdogs::AudioCodec {
public:
  FakeAudioCodec(std::shared_ptr<EncodeLog> log) : log_(std::move(log)) {}

  std::vector<std::uint8_t> encode(std::span<const std::int16_t> /*pcm*/) override {
    log_->add(false);
    return std::vector<std::uint8_t>(4, 0x51);
  }

private:
  std::shared_ptr<EncodeLog> log_;
};

/// The four factories a stream needs plus the counters a case reads: how many
/// captures were created (a new stream creates new ones) and how often the pacer
/// asked for a frame (zero growth means the stream's loop ended).
struct Parts {
  std::shared_ptr<EncodeLog> video = std::make_shared<EncodeLog>();
  std::shared_ptr<EncodeLog> audio = std::make_shared<EncodeLog>();
  std::shared_ptr<std::atomic<int>> sources = std::make_shared<std::atomic<int>>(0);
  std::shared_ptr<std::atomic<int>> latest = std::make_shared<std::atomic<int>>(0);
  /// Encoders built so far, and how many of the next encode() calls and encoder
  /// builds fail (ADR 0016's recovery cases).
  std::shared_ptr<std::atomic<int>> encoders = std::make_shared<std::atomic<int>>(0);
  std::shared_ptr<std::atomic<int>> failing_encodes = std::make_shared<std::atomic<int>>(0);
  std::shared_ptr<std::atomic<int>> failing_encoder_builds = std::make_shared<std::atomic<int>>(0);
  /// The GpuBackend the last video encoder was asked for (a GpuBackend as int).
  std::shared_ptr<std::atomic<int>> last_backend = std::make_shared<std::atomic<int>>(-1);
  /// How many of the next video captures fail to open (the screen's daemon is
  /// not back yet).
  std::shared_ptr<std::atomic<int>> refused_sources = std::make_shared<std::atomic<int>>(0);
  /// The size of the frames every fake capture publishes. 64x64 unless a case
  /// that looks at the picture (the "On the TV" marker, marker.hpp) wants more.
  int frame_width = 64;
  int frame_height = 64;
  /// Their Frame::scale: below 1 plays a screen Gamescope shrank to the stream.
  float frame_scale = 1.0f;
  /// The lost flag of the newest captures: lose_screen() sets them.
  std::mutex lost_mutex;
  std::vector<std::shared_ptr<std::atomic<bool>>> lost_flags;

  /// The PipeWire sockets video captures opened, in order (M6c's source switch).
  std::mutex socket_mutex;
  std::vector<std::filesystem::path> video_sockets;
  /// The size each video capture was asked to shrink the screen to.
  std::vector<std::pair<int, int>> video_sizes;

  std::vector<std::filesystem::path> opened_sockets() {
    std::lock_guard lock(socket_mutex);
    return video_sockets;
  }

  /// The screen's daemon went away: every capture built so far is lost.
  void lose_screen() {
    std::lock_guard lock(lost_mutex);
    for (auto &flag : lost_flags) {
      flag->store(true);
    }
  }

  std::shared_ptr<std::atomic<bool>> new_lost_flag() {
    std::lock_guard lock(lost_mutex);
    lost_flags.push_back(std::make_shared<std::atomic<bool>>(false));
    return lost_flags.back();
  }

  couchdogs::StreamFactory factory() {
    couchdogs::StreamFactory factory;
    factory.video = [this](const std::filesystem::path &socket, const std::string & /*node*/, int width, int height) {
      if (refused_sources->load() > 0) {
        refused_sources->fetch_sub(1);
        throw std::runtime_error("pipewire: cannot connect");
      }
      {
        std::lock_guard lock(socket_mutex);
        video_sockets.push_back(socket);
        video_sizes.emplace_back(width, height);
      }
      sources->fetch_add(1);
      return std::unique_ptr<couchdogs::FrameSource>(
          std::make_unique<FakeFrameSource>(latest, 0x20, new_lost_flag(), frame_width, frame_height, frame_scale));
    };
    factory.audio = [this](const std::filesystem::path & /*socket*/, int /*channels*/) {
      sources->fetch_add(1);
      return std::unique_ptr<couchdogs::AudioSource>(std::make_unique<FakeAudioSource>(new_lost_flag()));
    };
    factory.video_encoder = [this](const couchdogs::StreamConfig & /*config*/, const std::string & /*node*/,
                                   couchdogs::GpuBackend backend) {
      last_backend->store(static_cast<int>(backend));
      if (failing_encoder_builds->load() > 0) {
        failing_encoder_builds->fetch_sub(1);
        throw std::runtime_error("vaInitialize failed");
      }
      encoders->fetch_add(1);
      return std::unique_ptr<couchdogs::VideoCodec>(std::make_unique<FakeVideoCodec>(video, failing_encodes));
    };
    factory.audio_encoder = [this](int /*channels*/, int /*frame_ms*/) {
      return std::unique_ptr<couchdogs::AudioCodec>(std::make_unique<FakeAudioCodec>(audio));
    };
    return factory;
  }
};

/// A UDP socket on loopback for the client's side of a stream.
struct ClientSocket {
  boost::asio::io_context io;
  boost::asio::ip::udp::socket socket{io};

  ClientSocket() {
    using boost::asio::ip::udp;
    socket.open(udp::v4());
    socket.bind(udp::endpoint(boost::asio::ip::make_address("127.0.0.1"), 0));
  }

  boost::asio::ip::udp::endpoint endpoint() const {
    using boost::asio::ip::udp;
    return udp::endpoint(boost::asio::ip::make_address("127.0.0.1"), socket.local_endpoint().port());
  }

  void send_to(std::span<const std::uint8_t> datagram, int port) {
    using boost::asio::ip::udp;
    socket.send_to(boost::asio::buffer(datagram.data(), datagram.size()),
                   udp::endpoint(boost::asio::ip::make_address("127.0.0.1"),
                                 static_cast<unsigned short>(port)));
  }
};

/// Whether a datagram is waiting on `socket` by `timeout`. poll on the descriptor:
/// a read through asio would need an io_context running, and the cases must be
/// able to see that nothing arrives.
inline bool readable(boost::asio::ip::udp::socket &socket, std::chrono::milliseconds timeout) {
  pollfd waiting{socket.native_handle(), POLLIN, 0};
  return ::poll(&waiting, 1, static_cast<int>(timeout.count())) > 0;
}

/// One datagram from `socket`, which must be readable.
inline std::vector<std::uint8_t> receive_datagram(boost::asio::ip::udp::socket &socket) {
  std::vector<std::uint8_t> buffer(2048);
  boost::asio::ip::udp::endpoint from;
  const auto size = socket.receive_from(boost::asio::buffer(buffer), from);
  buffer.resize(size);
  return buffer;
}

/// Moonlight's frame type in a video packet: the 8-byte short header follows the
/// 32-byte RTP header, and its fourth byte is 2 for an IDR (packetizer.hpp).
inline std::uint8_t frame_type(const std::vector<std::uint8_t> &packet) {
  return packet.size() > 35 ? packet[35] : 0;
}

/// A ping as Moonlight sends it: the 16-byte payload from SETUP, then a sequence
/// number (moonlight::SS_PING).
inline std::array<std::uint8_t, 20> payload_ping(const std::array<std::uint8_t, 16> &payload) {
  std::array<std::uint8_t, 20> ping{};
  std::copy(payload.begin(), payload.end(), ping.begin());
  return ping;
}

} // namespace fake
