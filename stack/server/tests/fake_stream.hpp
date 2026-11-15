// Fakes for the stream layer (M6a Task 8): a screen that has frames without a
// PipeWire daemon, and encoders without a GPU, so the session and stream tests
// run the real threads and real UDP sockets with no device behind them.
//
// Ours, not copied: Wolf's tests ran GStreamer pipelines against a real PipeWire
// server (ADR 0015 removes GStreamer), so there is no upstream fake to port.

#pragma once

#include <array>
#include <atomic>
#include <chrono>
#include <cstdint>
#include <memory>
#include <mutex>
#include <optional>
#include <span>
#include <string>
#include <thread>
#include <vector>

#include <boost/asio.hpp>
#include <poll.h>

#include <capture.hpp>
#include <encoder.hpp>
#include <stream.hpp>

namespace fake {

/// One 64x64 BGRx frame: small enough for a packetizer test, a real size for the
/// encoder settings the stream would compute.
inline couchdogs::Frame frame(std::uint8_t mark = 0x20) {
  couchdogs::Frame frame;
  frame.width = 64;
  frame.height = 64;
  frame.stride = frame.width * 4;
  frame.drm_format = couchdogs::kDrmFormatXrgb8888;
  frame.data = std::make_shared<std::vector<std::uint8_t>>(
      static_cast<std::size_t>(frame.stride) * static_cast<std::size_t>(frame.height), mark);
  frame.at = std::chrono::steady_clock::now();
  return frame;
}

/// What a fake encoder was asked to do, readable while the stream's own thread
/// writes it.
struct EncodeLog {
  void add(bool force_idr) {
    std::lock_guard lock(mutex_);
    idr_flags_.push_back(force_idr);
  }

  int calls() const {
    std::lock_guard lock(mutex_);
    return static_cast<int>(idr_flags_.size());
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
};

/// A capture with no PipeWire daemon: the newest published frame, forever.
class FakeFrameSource final : public couchdogs::FrameSource {
public:
  FakeFrameSource(std::shared_ptr<std::atomic<int>> latest_calls, std::uint8_t mark)
      : latest_calls_(std::move(latest_calls)), frame_(frame(mark)) {}

  std::optional<couchdogs::Frame> latest() override {
    latest_calls_->fetch_add(1);
    return frame_;
  }

private:
  std::shared_ptr<std::atomic<int>> latest_calls_;
  couchdogs::Frame frame_;
};

/// Silence per read, with the 5 ms a real capture waits for a chunk:
/// chunk: the audio worker must not spin when a case pings it.
class FakeAudioSource final : public couchdogs::AudioSource {
public:
  bool read(std::span<std::int16_t> out, std::chrono::milliseconds /*timeout*/) override {
    std::this_thread::sleep_for(std::chrono::milliseconds(5));
    std::fill(out.begin(), out.end(), std::int16_t{0});
    return true;
  }
};

/// An encoder that answers with a fixed access unit and records what it was
/// asked, so no GPU is involved.
class FakeVideoCodec final : public couchdogs::VideoCodec {
public:
  FakeVideoCodec(std::shared_ptr<EncodeLog> log) : log_(std::move(log)) {}

  std::vector<std::uint8_t> encode(const couchdogs::Frame & /*frame*/, bool force_idr) override {
    log_->add(force_idr);
    return std::vector<std::uint8_t>(64, 0x42);
  }

private:
  std::shared_ptr<EncodeLog> log_;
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

  couchdogs::StreamFactory factory() {
    couchdogs::StreamFactory factory;
    factory.video = [this](const std::filesystem::path & /*socket*/, const std::string & /*node*/) {
      sources->fetch_add(1);
      return std::unique_ptr<couchdogs::FrameSource>(std::make_unique<FakeFrameSource>(latest, 0x20));
    };
    factory.audio = [this](const std::filesystem::path & /*socket*/, int /*channels*/) {
      sources->fetch_add(1);
      return std::unique_ptr<couchdogs::AudioSource>(std::make_unique<FakeAudioSource>());
    };
    factory.video_encoder = [this](const couchdogs::StreamConfig & /*config*/, const std::string & /*node*/) {
      return std::unique_ptr<couchdogs::VideoCodec>(std::make_unique<FakeVideoCodec>(video));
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
