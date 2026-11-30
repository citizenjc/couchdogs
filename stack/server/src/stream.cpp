// Couchdogs' streams (M6a Task 8). See stream.hpp for what this is and what
// changed from Wolf.
//
// Adapted from Wolf (games-on-whales/wolf, MIT) src/moonlight-server/rtp/
// udp-ping.cpp and the socket and pacing parts of src/moonlight-server/streaming/
// streaming.cpp at dfbcda0; changes: no GStreamer, the ping payload is matched by
// the session layer, sends are plain datagrams instead of Wolf's sendmmsg batch,
// and a stream stops by cancelling its pacer.

#include <stream.hpp>

#include <encode_process.hpp>

#include <algorithm>
#include <chrono>
#include <cstddef>
#include <cstdint>
#include <format>
#include <stdexcept>
#include <string_view>
#include <utility>

#include <sys/stat.h>

#include <boost/asio.hpp>
#include <helpers/logger.hpp>

namespace couchdogs {
namespace {

namespace asio = boost::asio;
using udp = asio::ip::udp;

/// The largest ping Moonlight sends is SS_PING (16 payload bytes plus a sequence
/// number). Wolf's buffer was 2048 bytes; keeping that leaves room for a client
/// that sends more than it needs to.
constexpr std::size_t kPingBufferBytes = 2048;

/// Wolf's pacing constants (streaming.cpp:405-415 at dfbcda0). Wolf capped a
/// batch at 16 packets or 64 KB, whichever is smaller, and set the rate to 80% of
/// a gigabit per millisecond from the negotiated packet size. Both are kept: they
/// keep a 60 Hz frame from arriving as one burst that a Wi-Fi link's queue would
/// drop.
constexpr std::size_t kMaxBatchPackets = 16;
constexpr std::size_t kMaxBatchBytes = 65536;
constexpr long kPacingBitsPerSecond = 1000000000L;
constexpr long kPacingPercent = 80;

/// The samples one Opus packet takes: 48 kHz times the frame length.
std::size_t opus_samples(int channels, int frame_ms) {
  const auto per_ms = static_cast<std::size_t>(channels) * 48000u / 1000u;
  return per_ms * static_cast<std::size_t>(std::max(1, frame_ms));
}

} // namespace

// --- The shared UDP ports ----------------------------------------------------

struct RtpPorts::Impl {
  Impl(int video, int audio) : video_socket(io), audio_socket(io) {
    bind(video_socket, video, "video");
    bind(audio_socket, audio, "audio");
  }

  /// Binds one port on every address, as Wolf did (udp::endpoint(udp::v4(), port)):
  /// a client may reach the server over Wi-Fi, Ethernet or loopback.
  static void bind(udp::socket &socket, int port, std::string_view name) {
    boost::system::error_code error;
    socket.open(udp::v4(), error);
    if (!error) {
      socket.set_option(asio::socket_base::reuse_address(true), error);
    }
    if (!error) {
      socket.bind(udp::endpoint(udp::v4(), static_cast<unsigned short>(port)), error);
    }
    if (error) {
      throw boost::system::system_error(error, std::format("cannot bind the {} UDP port {}", name, port));
    }
  }

  void receive(RtpChannel channel) {
    auto &socket = channel == RtpChannel::video ? video_socket : audio_socket;
    auto &buffer = channel == RtpChannel::video ? video_buffer : audio_buffer;
    auto &sender = channel == RtpChannel::video ? video_sender : audio_sender;
    socket.async_receive_from(asio::buffer(buffer), sender,
                              [this, channel](const boost::system::error_code &error, std::size_t bytes) {
                                if (error) {
                                  if (error != asio::error::operation_aborted) {
                                    logs::log(logs::warning, "[rtp] ping receive failed: {}", error.message());
                                  }
                                  return; // stopped
                                }
                                const auto &buffer =
                                    channel == RtpChannel::video ? video_buffer : audio_buffer;
                                const auto &sender =
                                    channel == RtpChannel::video ? video_sender : audio_sender;
                                if (on_ping) {
                                  try {
                                    on_ping(channel,
                                            sender,
                                            std::span<const std::uint8_t>(buffer.data(), bytes));
                                  } catch (const std::exception &handler_error) {
                                    // One bad ping must not stop the port: every other
                                    // client keeps streaming through it.
                                    logs::log(logs::warning, "[rtp] ping handler failed: {}",
                                              handler_error.what());
                                  }
                                }
                                receive(channel);
                              });
  }

  asio::io_context io;
  udp::socket video_socket;
  udp::socket audio_socket;
  std::array<std::uint8_t, kPingBufferBytes> video_buffer{};
  std::array<std::uint8_t, kPingBufferBytes> audio_buffer{};
  udp::endpoint video_sender;
  udp::endpoint audio_sender;
  OnPing on_ping;
  std::thread thread;
  bool started = false;
};

RtpPorts::RtpPorts(int video_port, int audio_port) : impl_(std::make_unique<Impl>(video_port, audio_port)) {}

RtpPorts::~RtpPorts() { stop(); }

void RtpPorts::start(OnPing on_ping) {
  if (impl_->started) {
    throw std::logic_error("the RTP ports are already started");
  }
  impl_->started = true;
  impl_->on_ping = std::move(on_ping);
  impl_->receive(RtpChannel::video);
  impl_->receive(RtpChannel::audio);
  impl_->thread = std::thread([this] { impl_->io.run(); });
  logs::log(logs::info,
            "[rtp] listening for pings on {} (video) and {} (audio)",
            impl_->video_socket.local_endpoint().port(),
            impl_->audio_socket.local_endpoint().port());
}

void RtpPorts::stop() {
  if (!impl_) {
    return;
  }
  impl_->io.stop();
  boost::system::error_code ignored;
  impl_->video_socket.close(ignored);
  impl_->audio_socket.close(ignored);
  if (impl_->thread.joinable()) {
    impl_->thread.join();
  }
}

bool RtpPorts::send(RtpChannel channel, std::span<const std::uint8_t> packet, const udp::endpoint &to) {
  boost::system::error_code error;
  auto &socket = channel == RtpChannel::video ? impl_->video_socket : impl_->audio_socket;
  socket.send_to(asio::buffer(packet.data(), packet.size()), to, 0, error);
  return !error;
}

int RtpPorts::video_port() const {
  return impl_->video_socket.local_endpoint().port();
}

int RtpPorts::audio_port() const {
  return impl_->audio_socket.local_endpoint().port();
}

// --- The factory --------------------------------------------------------------

StreamFactory real_stream_factory() {
  StreamFactory factory;
  factory.video = [](const std::filesystem::path &pipewire_socket, const std::string &node, int width, int height) {
    return std::unique_ptr<FrameSource>(std::make_unique<VideoCapture>(pipewire_socket, node, width, height));
  };
  factory.audio = [](const std::filesystem::path &pipewire_socket, int channels) {
    return std::unique_ptr<AudioSource>(std::make_unique<AudioCapture>(pipewire_socket, channels));
  };
  factory.video_encoder = [](const StreamConfig &config, const std::string &render_node, GpuBackend backend) {
    // In a helper process (ADR 0016): a GPU reset aborts the process holding a
    // VA context, and that must not be the server.
    return std::unique_ptr<VideoCodec>(std::make_unique<ProcessVideoEncoder>(config, render_node, backend));
  };
  factory.audio_encoder = [](int channels, int frame_ms) {
    return std::unique_ptr<AudioCodec>(std::make_unique<OpusEncoder>(channels, frame_ms));
  };
  return factory;
}

// --- One stream ---------------------------------------------------------------

Stream::Stream(StreamSettings settings, RtpPorts &ports, StreamFactory factory)
    : settings_(std::move(settings)), ports_(ports), factory_(std::move(factory)) {
  if (!settings_.pipewire_socket.empty()) {
    // The screen's run directory holds its PipeWire socket and its overlay's
    // frame file side by side (stack/images/screen/entry.sh).
    notice_.emplace(settings_.pipewire_socket.parent_path() / kNoticeFileName);
  }
}

Stream::~Stream() { stop(); }

void Stream::start() {
  if (video_thread_.joinable() || audio_thread_.joinable()) {
    throw std::logic_error("this stream is already started");
  }
  // The pacer throws for an fps the client never should have negotiated, and the
  // captures throw when the screen's PipeWire daemon is unreachable: both belong
  // to the caller (RTSP answers its 500), not to a worker thread.
  pacer_ = std::make_unique<Pacer>(settings_.config.fps, clock_);
  video_source_ = factory_.video(settings_.pipewire_socket, settings_.screen_node, settings_.config.width, settings_.config.height);
  audio_source_ = factory_.audio(settings_.pipewire_socket, settings_.config.audio_channels);
  {
    std::lock_guard lock(recovery_mutex_);
    source_socket_ = settings_.pipewire_socket;
    video_socket_ = settings_.pipewire_socket;
    audio_socket_ = settings_.pipewire_socket;
  }

  video_thread_ = std::thread([this] { run_video(); });
  audio_thread_ = std::thread([this] { run_audio(); });
  logs::log(logs::debug,
            "[stream {}] waiting for the client's pings ({} fps, {} kbit/s)",
            settings_.device,
            settings_.config.fps,
            settings_.config.bitrate_kbps);
}

void Stream::request_stop() {
  stop_.store(true, std::memory_order_release);
  ping_cv_.notify_all();
  if (pacer_) {
    pacer_->cancel();
  }
  // Under the lock, so a recovery that is between its stopped() check and its
  // wait cannot miss the notification.
  std::lock_guard lock(recovery_mutex_);
  recovery_cv_.notify_all();
}

void Stream::stop() {
  request_stop();
  if (video_thread_.joinable()) {
    video_thread_.join();
  }
  if (audio_thread_.joinable()) {
    audio_thread_.join();
  }
  if (recovery_thread_.joinable()) {
    recovery_thread_.join();
  }
}

void Stream::request_idr() { idr_requested_.store(true, std::memory_order_release); }

bool Stream::switch_source(const std::filesystem::path &pipewire_socket, bool joined, bool on_tv,
                           bool app_front) {
  std::lock_guard serial(switch_mutex_);
  bool moved = false;
  {
    std::lock_guard lock(recovery_mutex_);
    if (stopped()) {
      return false;
    }
    moved = pipewire_socket != source_socket_;
  }
  if (moved) {
    // Back home: the captures parked when the stream left are still connected,
    // unless the screen's daemon went away meanwhile (its screen restarted).
    const bool home = pipewire_socket == settings_.pipewire_socket;
    bool reuse_video = false;
    bool reuse_audio = false;
    if (home) {
      std::lock_guard lock(recovery_mutex_);
      reuse_video = parked_video_ && !parked_video_->lost();
      reuse_audio = parked_audio_ && !parked_audio_->lost();
    }
    // Outside the lock: opening a capture waits for the PipeWire daemon. A throw
    // leaves the current capture alone; the caller logs it (once per streak, as it
    // asks every second).
    std::unique_ptr<FrameSource> video;
    std::unique_ptr<AudioSource> audio;
    if (!reuse_video) {
      video = factory_.video(pipewire_socket, settings_.screen_node, settings_.config.width, settings_.config.height);
    }
    if (!reuse_audio) {
      audio = factory_.audio(pipewire_socket, settings_.config.audio_channels);
    }
    // Lost parked captures, closed after the lock is released.
    std::unique_ptr<FrameSource> stale_video;
    std::unique_ptr<AudioSource> stale_audio;
    std::lock_guard lock(recovery_mutex_);
    if (stopped()) {
      return false;
    }
    if (home) {
      // Only switch_source empties the parking, and switches are serialised.
      if (reuse_video) {
        video = std::move(parked_video_);
      }
      if (reuse_audio) {
        audio = std::move(parked_audio_);
      }
      stale_video = std::move(parked_video_);
      stale_audio = std::move(parked_audio_);
    }
    // Delivered the way a recovery delivers: the workers take them on their next
    // frame, video with an IDR, and a capture lost from now on is recovered on the
    // new screen.
    pending_video_ = std::move(video);
    pending_audio_ = std::move(audio);
    pending_video_socket_ = pipewire_socket;
    pending_audio_socket_ = pipewire_socket;
    source_socket_ = pipewire_socket;
    ++source_generation_;
  }
  // After the captures, so a switch that threw above leaves the device marked the
  // way it was (still its own screen). Also when the socket did not change: the
  // runner can answer the same socket with another screen id, and the three
  // seconds of words must still start.
  set_shown(joined, on_tv, app_front);
  return moved;
}

bool Stream::on_tv() const {
  std::lock_guard lock(marker_mutex_);
  return on_tv_;
}

std::pair<double, double> Stream::pointer_position() const {
  std::lock_guard lock(marker_mutex_);
  return {pointer_x_, pointer_y_};
}

Tap Stream::tap_at(double fx, double fy) {
  std::vector<NoticeItem> items;
  int width = 0;
  int height = 0;
  bool ring = false;
  int ring_width = 0;
  int ring_height = 0;
  bool joined = false;
  bool menu = false;
  {
    std::lock_guard lock(marker_mutex_);
    items = menu_items_;
    width = menu_width_;
    height = menu_height_;
    ring = ring_shown_;
    ring_width = ring_width_;
    ring_height = ring_height_;
    joined = joined_;
    menu = touch_menu_locked();
  }
  // A shown menu's file can be gone before the next frame notices: poll() runs
  // only per captured frame, and a still screen repeats the same one. The stat is
  // cheap and keeps the control thread off the reader's own lock.
  if (!items.empty()) {
    struct stat seen {};
    if (!notice_ || ::stat(notice_->path().c_str(), &seen) != 0) {
      items.clear();
    }
  }
  if (width > 0 && height > 0) {
    const int x = static_cast<int>(fx * width);
    const int y = static_cast<int>(fy * height);
    if (!items.empty()) {
      // The menu is showing: an item's box does it, anywhere else dismisses it
      // and still reaches the app (the same press, minus the menu).
      for (const auto &item : items) {
        if (x >= item.x && x < item.x + item.width && y >= item.y && y < item.y + item.height) {
          Tap tap;
          tap.kind = Tap::Kind::item;
          tap.item = item.id;
          return tap;
        }
      }
      Tap tap;
      tap.kind = Tap::Kind::dismiss;
      return tap;
    }
    if (ring && (joined || menu) && x >= 0 && y >= 0 && x < ring_width && y < ring_height) {
      Tap tap;
      tap.kind = Tap::Kind::open_menu;
      return tap;
    }
  }
  return Tap{};
}

bool Stream::touch_menu_locked() const {
  // ADR 0048: a touch-only device (no Moonlight pad) on its own screen with an
  // app in front. Its own Home takes taps, so it needs no way out.
  return !joined_ && app_front_ && pads_ == 0;
}

void Stream::restart_marker_clock_locked() {
  shown_at_ = std::chrono::steady_clock::now();
  ring_at_ = shown_at_ + settings_.marker_words;
  leave_hold_ = false;
}

void Stream::set_shown(bool joined, bool on_tv, bool app_front) {
  std::lock_guard lock(marker_mutex_);
  const bool had_menu = touch_menu_locked();
  const bool moved = joined != joined_ || on_tv != on_tv_;
  joined_ = joined;
  on_tv_ = on_tv;
  app_front_ = app_front;
  if (moved) {
    // A different screen: the words start again, and a hold that was filling as
    // the device left has done its job.
    restart_marker_clock_locked();
    // Another screen has its own pointer somewhere this stream never saw: the
    // drawn one waits for the device's next mouse input there.
    pointer_shown_ = false;
    pointer_synced_ = false;
    pointer_x_ = 0.5;
    pointer_y_ = 0.5;
  } else if (had_menu != touch_menu_locked()) {
    // The badge appeared or went: its words and its dim wait start again.
    restart_marker_clock_locked();
  }
}

void Stream::set_pad(int pad, bool present) {
  if (pad < 0 || pad > 7) {
    return;
  }
  std::lock_guard lock(marker_mutex_);
  const bool had_menu = touch_menu_locked();
  const auto bit = static_cast<std::uint8_t>(1u << pad);
  pads_ = present ? static_cast<std::uint8_t>(pads_ | bit) : static_cast<std::uint8_t>(pads_ & ~bit);
  if (had_menu != touch_menu_locked()) {
    // A pad arriving hides the badge and one leaving brings it back, words and
    // all, exactly as the badge's first appearance did.
    restart_marker_clock_locked();
  }
}

void Stream::show_pointer_locked() {
  pointer_shown_ = true;
  pointer_at_ = std::chrono::steady_clock::now();
}

void Stream::pointer_to(double x, double y) {
  std::lock_guard lock(marker_mutex_);
  pointer_x_ = std::clamp(x, 0.0, 1.0);
  pointer_y_ = std::clamp(y, 0.0, 1.0);
  pointer_synced_ = true;
  pointer_absolute_ = true;
  if (settings_.touch_screen) {
    // A phone's finger, sent as a mouse (ADR 0052): the finger is the pointer.
    pointer_shown_ = false;
  } else {
    show_pointer_locked();
  }
}

void Stream::pointer_by(int dx, int dy) {
  std::lock_guard lock(marker_mutex_);
  // In the screen's pixels, the way XTest moves X's pointer, and stopped at the
  // edges as X stops it, so the drawn pointer comes back with the real one. A
  // frame Gamescope shrank is `frame_scale_` of the screen, so the screen is
  // that much wider than the frame.
  const double screen_width = std::max(1.0, frame_width_ / static_cast<double>(frame_scale_));
  const double screen_height = std::max(1.0, frame_height_ / static_cast<double>(frame_scale_));
  pointer_x_ = std::clamp(pointer_x_ + dx / screen_width, 0.0, 1.0);
  pointer_y_ = std::clamp(pointer_y_ + dy / screen_height, 0.0, 1.0);
  pointer_absolute_ = false;
  show_pointer_locked();
}

void Stream::pointer_touched(double x, double y) {
  std::lock_guard lock(marker_mutex_);
  // A tap moves the screen's pointer too (the daemon taps with it), so a later
  // relative move starts there; a finger is its own pointer, so none is drawn.
  pointer_x_ = std::clamp(x, 0.0, 1.0);
  pointer_y_ = std::clamp(y, 0.0, 1.0);
  pointer_synced_ = true;
  pointer_shown_ = false;
}

std::optional<std::pair<double, double>> Stream::pointer_sync() {
  std::lock_guard lock(marker_mutex_);
  if (pointer_synced_) {
    return std::nullopt;
  }
  pointer_synced_ = true;
  return std::pair{pointer_x_, pointer_y_};
}

void Stream::pointer_used() {
  std::lock_guard lock(marker_mutex_);
  if (settings_.touch_screen && pointer_absolute_) {
    return; // a finger's tap or swipe (ADR 0052)
  }
  show_pointer_locked();
}

void Stream::set_leave_hold(bool down, std::chrono::milliseconds duration) {
  std::lock_guard lock(marker_mutex_);
  if (down) {
    leave_hold_ = true;
    leave_at_ = std::chrono::steady_clock::now();
    leave_duration_ = duration.count() > 0 ? duration : std::chrono::milliseconds{1000};
  } else {
    // The ring dims again kMarkerDimAfter after the hold is cancelled, not
    // straight back to the dim it had before it. A hold cancelled while the
    // words still show leaves the wait to start where the ring appears.
    if (leave_hold_) {
      ring_at_ = std::max(std::chrono::steady_clock::now(), shown_at_ + settings_.marker_words);
    }
    leave_hold_ = false;
  }
}

Frame Stream::marked(const Frame &frame, std::chrono::steady_clock::time_point now) {
  if (!frame.data) {
    return frame; // a capture that has only a size so far: nothing to blend into
  }
  MarkerState state = MarkerState::none;
  int progress = -1;
  int fade = -1;
  int dim = 255;
  int pointer_x = -1;
  int pointer_y = -1;
  {
    std::lock_guard lock(marker_mutex_);
    frame_width_ = frame.width;
    frame_height_ = frame.height;
    frame_scale_ = frame.scale > 0.0f ? frame.scale : 1.0f;
    if (pointer_shown_ && now - pointer_at_ < settings_.pointer_idle) {
      // The pixel under the tip; the last column and row are the edge's.
      pointer_x = std::min(frame.width - 1, static_cast<int>(pointer_x_ * frame.width));
      pointer_y = std::min(frame.height - 1, static_cast<int>(pointer_y_ * frame.height));
    }
    const auto since = std::chrono::duration_cast<std::chrono::milliseconds>(now - shown_at_);
    state = marker_state(joined_, on_tv_, since, settings_.marker_words, touch_menu_locked());
    fade = marker_fade_step(since, settings_.marker_words);
    const auto held = std::chrono::duration_cast<std::chrono::milliseconds>(now - leave_at_);
    if (leave_hold_ && held > leave_duration_ + kLeaveHoldGrace) {
      // The action fires at the hold's end and padd cancels just before it; a
      // hold still "down" well after that lost its cancel (padd restarted, a
      // datagram dropped), and must not leave a full "Leave" on the picture.
      leave_hold_ = false;
      ring_at_ = std::max(now, shown_at_ + settings_.marker_words);
    }
    if (joined_ && leave_hold_) {
      // The hold is drawn locally, from one message: the frame follows the
      // clock, so no per-frame notice travels anywhere.
      progress = leave_frame(held, leave_duration_, kLeaveFrames);
    }
    // The ring dims kMarkerDimAfter after it appeared, or after a hold ended
    // (ring_at_). A hold is never dimmed: it fills at full opacity. Only the
    // steps change, so the marked copy below is reused between them.
    dim = marker_dim_opacity(
        std::chrono::duration_cast<std::chrono::milliseconds>(now - ring_at_));
  }
  // The device's own notice ("Laptop joined", a prompt) and the join pill both
  // sit in the logo block's place; the notice is drawn last, so while it shows
  // it covers the join ring, as a toast covers the logo on its own screen.
  const NoticeFrame *notice = notice_ ? notice_->poll() : nullptr;
  const std::uint64_t notice_seq = notice ? notice_->seq() : 0;
  // The wait for a tap is answered here, on the one thread allowed to touch the
  // reader and the marker (ADR 0033): the menu's item boxes in this frame's
  // pixels, and the ring's drawn box for the state the frame carries. The control
  // thread reads the copies alone.
  std::vector<NoticeItem> items;
  if (notice) {
    items = notice_->items_for(frame.width, frame.height);
  }
  int ring_width = 0;
  int ring_height = 0;
  if (const auto *ring = marker_.art_for(state, frame.height)) {
    ring_width = ring->width;
    ring_height = ring->height;
  }
  {
    std::lock_guard lock(marker_mutex_);
    menu_items_ = std::move(items);
    menu_width_ = frame.width;
    menu_height_ = frame.height;
    ring_shown_ = state != MarkerState::none;
    ring_width_ = ring_width;
    ring_height_ = ring_height;
  }
  if (state == MarkerState::none && progress < 0 && pointer_x < 0 && !notice) {
    // Nothing to draw (its own screen, pointer idle): the copy is not needed
    // again until the next mark, which must not reuse it, since the capture may
    // now hand out a buffer at the address the last one had.
    marked_frame_.reset();
    marked_from_.reset();
    marked_state_ = MarkerState::none;
    marked_progress_ = -1;
    marked_fade_ = -1;
    marked_dim_ = -1;
    marked_pointer_x_ = -1;
    marked_pointer_y_ = -1;
    marked_notice_ = 0;
    return frame;
  }
  if (marked_frame_ && marked_state_ == state && marked_progress_ == progress && marked_fade_ == fade &&
      marked_dim_ == dim &&
      marked_pointer_x_ == pointer_x && marked_pointer_y_ == pointer_y && marked_notice_ == notice_seq &&
      marked_from_.get() == frame.data.get() &&
      marked_height_ == frame.height && marked_width_ == frame.width && marked_stride_ == frame.stride) {
    // The same captured picture and the same art as last tick: the copy from then
    // is still what this frame should show (the pacer repeats a still screen's
    // buffer). No second copy, and no marker drawn twice.
    Frame copy = frame;
    copy.data = marked_frame_;
    return copy;
  }
  if (!marked_frame_) {
    marked_frame_ = std::make_shared<std::vector<std::uint8_t>>();
  }
  // The capture's buffer is shared with the pacer and possibly another stream of
  // the same screen (capture.hpp): never blend into it.
  *marked_frame_ = *frame.data;
  marker_.draw(*marked_frame_, frame.width, frame.height, frame.stride, state, progress, fade,
               progress >= 0 ? 255 : dim);
  if (notice) {
    int x = 0;
    int y = 0;
    if (const auto *image = notice_->scaled_for(frame.width, frame.height, x, y)) {
      blend_bgra(*marked_frame_, frame.stride, frame.width, frame.height, *image, x, y);
    }
  }
  if (pointer_x >= 0) {
    // Over the pill, as a pointer is over everything on a screen.
    marker_.draw_pointer(*marked_frame_, frame.width, frame.height, frame.stride, pointer_x, pointer_y);
  }
  // Held until the next mark: `marked_from_` compares against a live buffer, so a
  // capture that reuses a freed address cannot pass for the picture it replaced.
  marked_from_ = frame.data;
  marked_state_ = state;
  marked_progress_ = progress;
  marked_fade_ = fade;
  marked_dim_ = dim;
  marked_pointer_x_ = pointer_x;
  marked_pointer_y_ = pointer_y;
  marked_notice_ = notice_seq;
  marked_height_ = frame.height;
  marked_width_ = frame.width;
  marked_stride_ = frame.stride;
  Frame copy = frame;
  copy.data = marked_frame_;
  return copy;
}

std::optional<udp::endpoint> Stream::wait_for_ping(RtpChannel channel) {
  std::unique_lock lock(ping_mutex_);
  auto &endpoint = channel == RtpChannel::video ? video_endpoint_ : audio_endpoint_;
  ping_cv_.wait(lock, [&] { return stopped() || endpoint.has_value(); });
  if (stopped() || !endpoint) {
    return std::nullopt;
  }
  return *endpoint;
}

void Stream::on_ping(RtpChannel channel, const udp::endpoint &sender) {
  {
    std::lock_guard lock(ping_mutex_);
    auto &endpoint = channel == RtpChannel::video ? video_endpoint_ : audio_endpoint_;
    if (endpoint) {
      // The first ping decides the destination, as Wolf's ping event did: a
      // client does not move its RTP port mid-stream, and a forged later ping
      // cannot redirect a running stream.
      return;
    }
    endpoint = sender;
  }
  ping_cv_.notify_all();
}

bool Stream::waiting(RtpChannel channel) const {
  std::lock_guard lock(ping_mutex_);
  const auto &endpoint = channel == RtpChannel::video ? video_endpoint_ : audio_endpoint_;
  return !stopped() && !endpoint.has_value();
}

void Stream::run_video() {
  const auto destination = wait_for_ping(RtpChannel::video);
  if (!destination) {
    return;
  }

  try {
    // The packetizer refuses a minimum above 255 while RTSP accepts up to 256 (a
    // Moonlight client sends its own minimum): clamp instead of answering 500.
    VideoPacketizer packetizer(settings_.config.packet_size,
                               settings_.config.fec_percentage,
                               std::clamp(settings_.config.min_fec_packets, 0, 255));
    std::unique_ptr<VideoCodec> encoder;
    bool need_idr = true;
    int encoder_failures = 0;
    auto encoder_retry_at = std::chrono::steady_clock::time_point{};
    std::uint64_t generation = 0;
    // An encoder that fails is dropped and built again a little later (ADR 0016:
    // on a GPU reset Mesa aborts the encoder's helper process, and the GPU needs
    // a moment before a new one opens). Only failures in a row count, so a stream
    // that recovered starts with a clean slate.
    const auto encoder_failed = [&](const std::exception &error) {
      encoder.reset();
      ++encoder_failures;
      if (encoder_failures >= settings_.recovery.max_encoder_failures) {
        throw std::runtime_error(
            std::format("the encoder failed {} times in a row, last: {}", encoder_failures, error.what()));
      }
      logs::log(logs::warning,
                "[stream {}] encoder failed ({} of {}), building it again: {}",
                settings_.device,
                encoder_failures,
                settings_.recovery.max_encoder_failures,
                error.what());
      encoder_retry_at = std::chrono::steady_clock::now() + settings_.recovery.retry_delay;
    };

    while (!stopped()) {
      if (take_video_source(generation)) {
        // A restarted Gamescope may come back at another size or format; an IDR
        // costs one frame and gives the client's decoder a clean start either way.
        need_idr = true;
      }
      if (video_source_->lost()) {
        // The pacer keeps repeating the last picture from the lost capture, so
        // the client sees a still frame instead of nothing while the screen
        // comes back.
        start_recovery(generation);
      }
      const auto frame = pacer_->next(*video_source_);
      if (!frame) {
        return; // the pacer was cancelled
      }
      if (!encoder) {
        if (std::chrono::steady_clock::now() < encoder_retry_at) {
          continue;
        }
        try {
          // Built on the first frame: the encoder's filter graph depends on the
          // captured frame's size and pixel format, not only on the negotiation.
          encoder = factory_.video_encoder(settings_.config, settings_.render_node, settings_.backend);
        } catch (const std::exception &error) {
          encoder_failed(error);
          continue;
        }
        // A new encoder starts a new picture chain: the client's decoder can only
        // take it from an IDR.
        need_idr = true;
      }
      // Moonlight's decoder needs an IDR to start, and another whenever it asks
      // for one (Task 9's control channel calls request_idr).
      const bool idr = idr_requested_.exchange(false, std::memory_order_acq_rel) || need_idr;
      // A device that shows another screen gets the join ring in its picture, and
      // a device using its mouse the pointer (marker.hpp); otherwise this hands
      // the frame straight through.
      const auto picture = marked(*frame, clock_.now());
      std::vector<std::uint8_t> unit;
      try {
        unit = encoder->encode(picture, idr);
      } catch (const std::exception &error) {
        encoder_failed(error); // the next encoder starts with an IDR anyway
        continue;
      }
      if (unit.empty()) {
        // The encoder held this frame (a driver that lags); the next tick sends
        // the next one rather than blocking the pacer.
        continue;
      }
      if (encoder_failures > 0) {
        logs::log(logs::info, "[stream {}] encoder back after {} failure(s)", settings_.device, encoder_failures);
        encoder_failures = 0;
      }
      send_video_frame(packetizer.packetize(unit, idr), *destination);
      need_idr = false;
    }
  } catch (const std::exception &error) {
    // A video failure ends the stream: there is nothing left to show, so
    // streaming() must stop calling the device busy. An audio failure below only
    // costs the sound, because the picture keeps going.
    failed_.store(true, std::memory_order_release);
    logs::log(logs::error, "[stream {}] video stopped: {}", settings_.device, error.what());
  }
}

void Stream::start_recovery(std::uint64_t generation) {
  std::lock_guard lock(recovery_mutex_);
  if (recovering_ || generation != source_generation_ || stopped()) {
    return;
  }
  if (recovery_thread_.joinable()) {
    recovery_thread_.join(); // the previous recovery, already finished
  }
  recovering_ = true;
  recovery_thread_ = std::thread([this] { recover(); });
}

void Stream::recover() {
  logs::log(logs::warning, "[stream {}] lost the screen, asking the runner for it again", settings_.device);
  {
    std::unique_lock lock(recovery_mutex_);
    if (recovered_at_ != std::chrono::steady_clock::time_point{} &&
        std::chrono::steady_clock::now() - recovered_at_ < settings_.recovery.screen_give_up) {
      recovery_cv_.wait_for(lock, settings_.recovery.retry_delay, [this] { return stopped(); });
    }
  }
  const auto give_up_at = std::chrono::steady_clock::now() + settings_.recovery.screen_give_up;
  std::string last_error = "no attempt finished";
  while (!stopped()) {
    try {
      if (settings_.reopen_screen) {
        // The runner starts a screen whose container exited (Gamescope ends on a
        // GPU reset and takes the container with it) and answers at once for one
        // that is still up.
        settings_.reopen_screen();
      }
      // Both captures, always: they share the screen's daemon, so when one lost
      // it the other did too, or will within a moment. On the screen captured
      // now, which a switch_source may have changed.
      std::filesystem::path socket;
      {
        std::lock_guard lock(recovery_mutex_);
        socket = source_socket_;
      }
      auto video = factory_.video(socket, settings_.screen_node, settings_.config.width, settings_.config.height);
      auto audio = factory_.audio(socket, settings_.config.audio_channels);
      std::lock_guard lock(recovery_mutex_);
      if (socket != source_socket_) {
        // A switch moved the stream meanwhile and already delivered captures of
        // the new screen: these are of the old one.
        recovering_ = false;
        return;
      }
      // Replaces a capture an earlier recovery left for a worker that never took
      // it (an audio worker still waiting for its ping).
      pending_video_ = std::move(video);
      pending_audio_ = std::move(audio);
      pending_video_socket_ = socket;
      pending_audio_socket_ = socket;
      ++source_generation_;
      recovered_at_ = std::chrono::steady_clock::now();
      recovering_ = false;
      logs::log(logs::info, "[stream {}] screen reached again", settings_.device);
      return;
    } catch (const std::exception &error) {
      last_error = error.what();
    }
    std::unique_lock lock(recovery_mutex_);
    if (std::chrono::steady_clock::now() + settings_.recovery.retry_delay >= give_up_at) {
      break;
    }
    recovery_cv_.wait_for(lock, settings_.recovery.retry_delay, [this] { return stopped(); });
  }
  std::lock_guard lock(recovery_mutex_);
  recovering_ = false;
  if (!stopped()) {
    // Nothing left to show: fail like any other video failure, so the session
    // layer stops calling the device busy, and end the video worker.
    failed_.store(true, std::memory_order_release);
    logs::log(logs::error, "[stream {}] the screen did not come back: {}", settings_.device, last_error);
    pacer_->cancel();
  }
}

bool Stream::take_video_source(std::uint64_t &generation) {
  std::unique_ptr<FrameSource> old; // closed after the lock is released
  std::lock_guard lock(recovery_mutex_);
  if (!pending_video_) {
    return false;
  }
  old = std::move(video_source_);
  if (leaves_home(video_socket_, pending_video_socket_) && old && !old->lost()) {
    parked_video_ = std::move(old);
  }
  video_source_ = std::move(pending_video_);
  video_socket_ = pending_video_socket_;
  generation = source_generation_;
  return true;
}

void Stream::take_audio_source(std::uint64_t &generation) {
  std::unique_ptr<AudioSource> old; // closed after the lock is released
  std::lock_guard lock(recovery_mutex_);
  if (pending_audio_) {
    old = std::move(audio_source_);
    if (leaves_home(audio_socket_, pending_audio_socket_) && old && !old->lost()) {
      parked_audio_ = std::move(old);
    }
    audio_source_ = std::move(pending_audio_);
    audio_socket_ = pending_audio_socket_;
    generation = source_generation_;
  }
}

bool Stream::leaves_home(const std::filesystem::path &from, const std::filesystem::path &to) const {
  return from == settings_.pipewire_socket && to != settings_.pipewire_socket;
}

void Stream::run_audio() {
  const auto destination = wait_for_ping(RtpChannel::audio);
  if (!destination) {
    return;
  }

  try {
    AudioPacketizer packetizer(settings_.config.encrypt_audio,
                               settings_.aes_key,
                               settings_.aes_key_id,
                               settings_.config.audio_packet_ms);
    auto encoder = factory_.audio_encoder(settings_.config.audio_channels, settings_.config.audio_packet_ms);
    std::vector<std::int16_t> pcm(opus_samples(settings_.config.audio_channels,
                                               settings_.config.audio_packet_ms));
    const auto timeout = std::chrono::milliseconds(std::max(1, settings_.config.audio_packet_ms));
    std::uint64_t generation = 0;
    while (!stopped()) {
      take_audio_source(generation);
      if (audio_source_->lost()) {
        start_recovery(generation);
      }
      if (!audio_source_->read(pcm, timeout)) {
        continue; // no audio yet; the capture kept what it had
      }
      const auto packets = packetizer.packetize(encoder->encode(pcm));
      for (const auto &packet : packets) {
        if (!ports_.send(RtpChannel::audio, packet, *destination)) {
          if (!send_failure_logged_.exchange(true, std::memory_order_acq_rel)) {
            logs::log(logs::warning,
                      "[stream {}] the client's audio port stopped accepting packets",
                      settings_.device);
          }
          break;
        }
      }
    }
  } catch (const std::exception &error) {
    logs::log(logs::error, "[stream {}] audio stopped: {}", settings_.device, error.what());
  }
}

void Stream::send_video_frame(const std::vector<Packet> &packets, const udp::endpoint &to) {
  // Wolf's video send (streaming.cpp:231-310 at dfbcda0), kept: the rate is 80%
  // of a gigabit per millisecond from the packet size, a batch is at most 16
  // packets (or 64 KB, Sunshine's limit per send), and a frame's send window
  // carries into the next frame so frames do not pile up bursts when the link is
  // the limit. What is gone is GStreamer's buffer list and Wolf's sendmmsg: our
  // packets are already vectors, so a batch is a plain loop of datagrams.
  const auto packet_size = std::max(16, settings_.config.packet_size);
  const auto max_batch = std::min(kMaxBatchPackets, kMaxBatchBytes / static_cast<std::size_t>(packet_size));
  const auto per_ms = static_cast<std::size_t>(
      std::max(1L, kPacingBitsPerSecond * kPacingPercent / 100 / 1000 / (packet_size * 8L)));

  auto window_start = std::max(next_frame_start_, std::chrono::steady_clock::now());
  std::size_t sent = 0;
  std::size_t in_window = 0;
  while (sent < packets.size()) {
    if (stopped()) {
      return;
    }
    if (in_window == per_ms) {
      // One millisecond of this frame's budget is spent: continue no earlier than
      // its share of the window. A new window starts every millisecond, so the
      // sleep is under a millisecond and stop() is never held up by much.
      const auto due = window_start + std::chrono::nanoseconds(1'000'000) *
                                           static_cast<long long>(sent) /
                                           static_cast<long long>(per_ms);
      if (const auto now = std::chrono::steady_clock::now(); now < due) {
        std::this_thread::sleep_until(due);
      }
      in_window = 0;
      continue;
    }

    const auto batch = std::min({per_ms - in_window, max_batch, packets.size() - sent});
    for (std::size_t index = 0; index < batch; ++index) {
      if (!ports_.send(RtpChannel::video, packets[sent + index], to)) {
        if (!send_failure_logged_.exchange(true, std::memory_order_acq_rel)) {
          logs::log(logs::warning,
                    "[stream {}] the client's video port stopped accepting packets",
                    settings_.device);
        }
        return;
      }
    }
    sent += batch;
    in_window += batch;
  }
  next_frame_start_ = window_start + std::chrono::nanoseconds(1'000'000) * static_cast<long long>(sent) /
                                         static_cast<long long>(per_ms);
}

} // namespace couchdogs
