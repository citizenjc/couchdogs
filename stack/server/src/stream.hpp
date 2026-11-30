// Couchdogs' streams (M6a Task 8): a launched, announced session becomes a
// pacer-driven encoder whose RTP packets leave the video and audio sockets the
// client pinged.
//
// Adapted from Wolf (games-on-whales/wolf, MIT) src/moonlight-server/rtp/
// udp-ping.cpp and the socket and pacing parts of src/moonlight-server/streaming/
// streaming.cpp at dfbcda0; changes: GStreamer's appsink, buffer lists and
// sendmmsg batch are one loop per channel over a FrameSource, a VideoPacketizer
// and a plain UDP send (ADR 0015 removes GStreamer, and Wolf's platform send
// batch is Linux syscall code we do not need yet), the ping payload is matched by
// the session layer instead of Wolf's event bus, a failing send is logged once per
// stream instead of per packet, and a stream stops by cancelling its pacer instead
// of by tearing down a pipeline.

#pragma once

#include <array>
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <filesystem>
#include <functional>
#include <memory>
#include <mutex>
#include <optional>
#include <span>
#include <string>
#include <thread>
#include <utility>
#include <vector>

#include <boost/asio/ip/udp.hpp>

#include <capture.hpp>
#include <encoder.hpp>
#include <marker.hpp>
#include <notice_frame.hpp>
#include <pacer.hpp>
#include <packetizer.hpp>
#include <rtsp.hpp>

namespace couchdogs {

/// Moonlight's two RTP streams. The client pings the port SETUP named and then
/// receives on that same port from the same server socket.
enum class RtpChannel { video, audio };

/// The video and audio UDP sockets, one of each for every stream on the server.
///
/// A ping tells the server where to send: the sender's address and port become
/// that stream's destination. So the sockets cannot belong to a stream (TEARDOWN,
/// relaunch and a second device would each need to bind the same advertised
/// ports); Wolf kept one socket per port and so do we (rtp/udp-ping.cpp at
/// dfbcda0). Sends happen on the stream's thread while the ping reads run on this
/// object's thread, which is the concurrency Wolf shipped.
class RtpPorts {
public:
  /// A ping: which channel it came on, who sent it, and its bytes (Moonlight's
  /// SS_PING: the 16-byte payload SETUP handed the client, then a sequence
  /// number; Wolf also accepted a bare 4-byte ping).
  using OnPing =
      std::function<void(RtpChannel, const boost::asio::ip::udp::endpoint &, std::span<const std::uint8_t>)>;

  /// Binds both ports in the calling thread, so a taken port is an exception the
  /// caller sees. 0 lets the kernel choose, which the tests use; the real ports
  /// are then in video_port() and audio_port().
  RtpPorts(int video_port, int audio_port);
  ~RtpPorts();

  RtpPorts(const RtpPorts &) = delete;
  RtpPorts &operator=(const RtpPorts &) = delete;

  /// Starts reading pings on their own thread. `on_ping` runs there and must not
  /// throw. Call once.
  void start(OnPing on_ping);

  /// Closes both sockets and joins the reading thread. Safe to call twice.
  void stop();

  /// One datagram to `to`, or false when the socket refused it.
  bool send(RtpChannel channel, std::span<const std::uint8_t> packet,
            const boost::asio::ip::udp::endpoint &to);

  int video_port() const;
  int audio_port() const;

private:
  struct Impl;
  std::unique_ptr<Impl> impl_;
};

/// Everything a stream needs from its launch and its ANNOUNCE.
struct StreamSettings {
  std::string device;
  StreamConfig config;
  /// The launch's AES key and key id (Moonlight's rikey and rikeyid). Only used
  /// when the client asked for encrypted audio, and never logged.
  std::array<std::uint8_t, 16> aes_key{};
  std::uint32_t aes_key_id = 0;
  /// The screen the runner opened for this device: where the capture connects.
  std::filesystem::path pipewire_socket;
  /// The screen's Gamescope node in that PipeWire daemon.
  std::string screen_node = "gamescope";
  /// The GPU's DRM render node the video encoder runs on.
  std::string render_node;
  /// Which GPU API the encoder uses (GPU_VENDOR, ADR 0023).
  GpuBackend backend = GpuBackend::Vaapi;
  /// Asks the runner for this device's screen again. The stream calls it when the
  /// screen's PipeWire daemon went away (its Gamescope exited, say on a GPU
  /// reset), so the runner starts the screen again while the client stays
  /// connected. May block (an HTTP call) and may throw; empty in tests that do
  /// not care.
  std::function<void()> reopen_screen;
  /// How hard a stream tries to get its encoder and its screen back (ADR 0016).
  struct Recovery {
    /// Between two attempts to build an encoder or to reach the screen again.
    std::chrono::milliseconds retry_delay{1000};
    /// Encoder failures in a row (no frame sent in between) before the stream
    /// gives up. With retry_delay that is about ten seconds, longer than a GPU
    /// reset takes.
    int max_encoder_failures = 10;
    /// How long the screen may stay unreachable before the stream gives up.
    std::chrono::milliseconds screen_give_up{60000};
  } recovery;
  /// How long the "On the TV" pill keeps its words after the stream switched to
  /// another screen (marker.hpp). A stream that never shows another screen never
  /// draws it, so this costs nothing on a device's own screen; a test shortens it
  /// rather than waiting three seconds.
  std::chrono::milliseconds marker_words{kMarkerWords};
  /// How long the drawn mouse pointer stays after the device's last mouse move,
  /// click or scroll (marker.hpp); a test shortens it.
  std::chrono::milliseconds pointer_idle{kPointerIdle};
  /// The device was paired as a Handheld, Phone or Tablet (ADR 0052,
  /// touch_device_name). Moonlight's Android client sends a finger as an
  /// absolute move and a left click (ADR 0051), so on such a device an absolute
  /// move, and a click or scroll after one, is a finger and draws no pointer.
  /// A relative move (Moonlight's trackpad mode) still shows it.
  bool touch_screen = false;
};

/// Creates the machine-backed parts of a stream. Four functions rather than a
/// class so a test supplies fakes (no PipeWire, no GPU) while the stream's own
/// threads run for real.
struct StreamFactory {
  /// `width` x `height` is the stream's size, which the capture asks the
  /// screen to shrink its frames to (VideoCapture).
  std::function<std::unique_ptr<FrameSource>(const std::filesystem::path &pipewire_socket, const std::string &node, int width, int height)>
      video;
  std::function<std::unique_ptr<AudioSource>(const std::filesystem::path &pipewire_socket, int channels)> audio;
  std::function<std::unique_ptr<VideoCodec>(const StreamConfig &config, const std::string &render_node, GpuBackend backend)> video_encoder;
  std::function<std::unique_ptr<AudioCodec>(int channels, int frame_ms)> audio_encoder;
};

/// The factory a served stream uses: PipeWire capture and libavcodec encoders.
StreamFactory real_stream_factory();

/// What a tap or left click on the stream did with the join ring's menu (ADR
/// 0033): it passed through to the app, opened the menu, did one of its items,
/// or dismissed the shown menu (which also passes to the app).
struct Tap {
  enum class Kind { pass, open_menu, item, dismiss } kind = Kind::pass;
  /// The item id for Kind::item ("back", "leave" or "close").
  std::string item;
};

/// One device's stream: it waits for the client's pings, then turns the screen's
/// frames into RTP packets at the negotiated rate, and the screen's audio into
/// Opus packets.
///
/// start() creates the captures (which throws when the screen's PipeWire daemon
/// is unreachable, so the caller can answer the client) and the two workers. Each
/// worker waits for its own ping; video sends its first frame as an IDR.
/// request_stop() only tells the threads to end and returns at once; stop() also
/// joins them, which can take as long as the call they are in: a runner call
/// asking for the screen again (up to the runner client's timeout) or an encoder
/// that is still opening (ProcessVideoEncoder's open timeout).
///
/// A stream outlives its encoder and its screen (ADR 0016): an encoder that fails
/// (the helper process died on a GPU reset) is built again after
/// `recovery.retry_delay` and the next frame is an IDR; a capture that lost the
/// screen's daemon makes a third thread ask the runner for the screen again and
/// reconnect both captures, while the video worker keeps sending the last
/// picture. Only when that does not work within the recovery limits does the
/// stream fail.
class Stream {
public:
  Stream(StreamSettings settings, RtpPorts &ports, StreamFactory factory);
  ~Stream();

  Stream(const Stream &) = delete;
  Stream &operator=(const Stream &) = delete;

  /// Starts the workers. Throws when a capture cannot open or the fps is not a
  /// usable rate.
  void start();

  /// Tells every thread to end without waiting for them: the stream sends
  /// nothing more once its current packet batch is out. Safe to call twice.
  void request_stop();

  /// request_stop(), then joins every thread. Safe to call twice.
  void stop();

  /// Encodes the next frame as an IDR, which Moonlight asks for when its decoder
  /// lost the picture (Wolf's IDRRequestEvent).
  void request_idr();

  /// Captures another screen from now on (M6c: a device that joined the TV sees
  /// the TV's screen, and its own again when it leaves). Opens both captures on
  /// `pipewire_socket` and hands them to the workers like a recovery does, so the
  /// next frame is an IDR and a size change rebuilds the encoder. False when the
  /// stream already captures that socket or has stopped. Throws when the screen
  /// is not reachable; the current capture stays and the caller asks again
  /// later. May block while the captures open; not for the ping or control
  /// threads.
  ///
  /// `joined` says whether that screen is another one (not the device's own) and
  /// `on_tv` whether it is the TV: together they decide the pill the guest sees
  /// (marker.hpp, ADR 0033). Both are set even when the socket did not change
  /// (the answer above is only about captures), and only once the captures are
  /// in place, so a failed switch cannot mark a device's own picture.
  /// `app_front` is whether an app (not the shell) is in front of the device's
  /// own screen: with no pad and no join, it shows the touch menu's badge
  /// (ADR 0048).
  bool switch_source(const std::filesystem::path &pipewire_socket, bool joined = false,
                     bool on_tv = false, bool app_front = false);

  /// Whether this stream shows the TV, and so marks its frames. For a test, and
  /// for the log line a join writes.
  bool on_tv() const;

  /// A tap or left click at `fx`, `fy`, fractions of the frame: what it does
  /// with the join ring's menu (ADR 0033). A shown menu's item box makes `item`;
  /// a tap elsewhere while it shows dismisses the menu and still reaches the
  /// app; the ring itself opens the menu; anything else passes. The menu boxes
  /// and the ring's box come from the snapshot the video worker publishes after
  /// each frame, so the control thread never touches the single-threaded
  /// NoticeReader or Marker.
  Tap tap_at(double fx, double fy);

  /// Where the device's pointer is, as fractions of the frame, so a left click
  /// can ask tap_at about its own position. Called from the control thread.
  std::pair<double, double> pointer_position() const;

  /// A hold started or ended on the device whose screen this stream shows
  /// (`down`): the pill grows into "Leave" and its meter fills over `duration`,
  /// drawn by this stream locally (marker.hpp). Ignored while the stream is not
  /// joined: nothing fills on a device's own screen, where its own screen's
  /// overlay draws the Home progress instead.
  void set_leave_hold(bool down, std::chrono::milliseconds duration);

  /// A Moonlight pad appeared (`present`) or left the device whose stream this
  /// is (ADR 0048). The touch menu's badge shows only while no pad is known,
  /// so a pad hides it and a pad leaving brings it back.
  void set_pad(int pad, bool present);

  /// The device's mouse, as the control channel forwards it to the screen
  /// (ADR 0028), so this stream can draw the pointer Gamescope's capture leaves
  /// out. The position is the stream's own reckoning of the screen's pointer:
  /// an absolute move sets it (fractions of the screen), a relative one adds
  /// screen pixels and stops at the edges the way X does, a finger moves it
  /// without showing it, and a click or scroll shows it where it is. It shows
  /// for StreamSettings::pointer_idle after the last move, click or scroll. On a
  /// touch screen (StreamSettings::touch_screen) an absolute move is a finger
  /// too, and so is a click or scroll whose last move was absolute.
  /// Called from the control thread.
  void pointer_to(double x, double y);
  void pointer_by(int dx, int dy);
  void pointer_touched(double x, double y);
  void pointer_used();
  /// Where the screen's X pointer has to be put before a relative move, so the
  /// drawn pointer and the real one are the same: a relative move goes on from
  /// wherever X's pointer is (a fresh screen has it in the bottom-right corner),
  /// while this stream's reckoning starts in the middle. Once per stream and
  /// after a switch to another screen; nothing once an absolute move or a
  /// finger has put X's pointer somewhere this stream knows. Marks it put.
  std::optional<std::pair<double, double>> pointer_sync();

  /// The ping for `channel` arrived from `sender`. The first one decides where
  /// that channel sends; the worker then starts. Called from the ping thread.
  void on_ping(RtpChannel channel, const boost::asio::ip::udp::endpoint &sender);

  /// Whether this channel is still waiting for its first ping. The legacy 4-byte
  /// ping's match needs it.
  bool waiting(RtpChannel channel) const;

  /// Whether the video worker gave up (a capture or encoder failed after start),
  /// leaving a stream object that can never send. /serverinfo must not call such a
  /// device busy.
  bool failed() const { return failed_.load(std::memory_order_acquire); }

  const std::string &device() const { return settings_.device; }

private:
  void run_video();
  void run_audio();

  /// Waits until `channel` has a destination, or the stream stops. Nothing when
  /// it stopped first.
  std::optional<boost::asio::ip::udp::endpoint> wait_for_ping(RtpChannel channel);

  bool stopped() const { return stop_.load(std::memory_order_acquire); }

  /// Starts the recovery thread unless one is already running or the caller's
  /// capture is older than the newest recovery's (`generation`: that recovery's
  /// capture is waiting for the caller). Called by either worker when its
  /// capture is lost.
  void start_recovery(std::uint64_t generation);
  /// The recovery thread: asks for the screen again and opens new captures, until
  /// it has them, the stream stops, or `recovery.screen_give_up` passes.
  void recover();
  /// Takes the new capture the recovery thread left for this worker, if any, and
  /// sets `generation` to the recovery that made it.
  bool take_video_source(std::uint64_t &generation);
  void take_audio_source(std::uint64_t &generation);
  /// True when a worker's capture moves from the device's own screen to another
  /// one: the old capture is parked, not closed.
  bool leaves_home(const std::filesystem::path &from, const std::filesystem::path &to) const;

  /// Sends one frame's packets the way Wolf's video sink did: in batches of at
  /// most 16, spread over the frame's send window.
  void send_video_frame(const std::vector<Packet> &packets, const boost::asio::ip::udp::endpoint &to);

  /// The frame to encode: the captured one, or a marked copy when the stream
  /// shows another screen or the device's pointer is showing.
  Frame marked(const Frame &frame, std::chrono::steady_clock::time_point now);

  /// Records what the stream shows, dating the switch for the pill's words.
  void set_shown(bool joined, bool on_tv, bool app_front = false);
  /// Whether the touch menu's badge belongs on the picture right now. Under
  /// marker_mutex_.
  bool touch_menu_locked() const;
  /// RESTARTS the words and the ring's dim wait after a visibility change.
  /// Under marker_mutex_.
  void restart_marker_clock_locked();
  /// Marks the pointer used now. Under marker_mutex_.
  void show_pointer_locked();

  StreamSettings settings_;
  RtpPorts &ports_;
  StreamFactory factory_;
  SteadyClock clock_;
  std::unique_ptr<Pacer> pacer_;
  std::unique_ptr<FrameSource> video_source_;
  std::unique_ptr<AudioSource> audio_source_;

  mutable std::mutex ping_mutex_;
  std::condition_variable ping_cv_;
  std::optional<boost::asio::ip::udp::endpoint> video_endpoint_;
  std::optional<boost::asio::ip::udp::endpoint> audio_endpoint_;

  std::atomic<bool> stop_{false};
  std::atomic<bool> idr_requested_{false};
  /// Set when the video worker could not continue; see failed().
  std::atomic<bool> failed_{false};
  /// One log line per stream about a refused send, not one per packet: a client
  /// that went away would otherwise fill the log at 60 frames a second. Both
  /// workers share it.
  std::atomic<bool> send_failure_logged_{false};
  /// Where the next frame's send window starts (Wolf's pacing.next_frame_start).
  std::chrono::steady_clock::time_point next_frame_start_ = std::chrono::steady_clock::now();

  std::thread video_thread_;
  std::thread audio_thread_;

  std::mutex recovery_mutex_;
  std::condition_variable recovery_cv_;
  bool recovering_ = false;
  /// How many recoveries delivered captures. A worker whose capture is from an
  /// older one has a newer capture waiting, so its lost one starts nothing. A
  /// counter rather than "a capture is waiting": the audio worker of a client
  /// that never pinged audio never takes its capture, and that must not block
  /// the next recovery.
  std::uint64_t source_generation_ = 0;
  /// When the last recovery delivered: a screen lost again soon after waits
  /// `recovery.retry_delay` before the next try, so a daemon that accepts and
  /// drops at once does not make a busy loop of runner calls.
  std::chrono::steady_clock::time_point recovered_at_{};
  std::unique_ptr<FrameSource> pending_video_;
  std::unique_ptr<AudioSource> pending_audio_;
  /// The screen the stream captures now: settings_.pipewire_socket until a
  /// switch_source. A recovery reconnects to this one.
  std::filesystem::path source_socket_;
  /// Serialises switch_source calls, so two switches never open captures at once.
  std::mutex switch_mutex_;
  /// The screens the workers' captures and the waiting ones show, so a take can
  /// tell a capture of the device's own screen.
  std::filesystem::path video_socket_;
  std::filesystem::path audio_socket_;
  std::filesystem::path pending_video_socket_;
  std::filesystem::path pending_audio_socket_;
  /// The device's own screen's captures while the stream shows another screen.
  /// Kept connected (still draining frames) instead of closed: on 2026-11-20 a
  /// device's Gamescope segfaulted in its Vulkan driver at the moment a join
  /// closed the capture of its node, twice in four joins, which also left the
  /// device unable to come back. Reused when the stream returns home.
  std::unique_ptr<FrameSource> parked_video_;
  std::unique_ptr<AudioSource> parked_audio_;
  std::thread recovery_thread_;

  /// The pill's art, decoded once for the process (marker.hpp).
  Marker marker_{marker_art()};
  /// What the stream shows and when it started to, plus the hold the device's
  /// pads told us about: written by switch_source's caller (the session layer's
  /// poll) and by the control channel, read by the video worker, so under a
  /// mutex rather than the atomics lone flags would need.
  mutable std::mutex marker_mutex_;
  bool joined_ = false;
  bool on_tv_ = false;
  /// Whether an app is in front of the device's own screen (the source poll's
  /// answer), and the Moonlight pads the control channel has told this stream
  /// about, one bit each. Together with `joined_` they decide the touch menu's
  /// badge (ADR 0048).
  bool app_front_ = false;
  std::uint8_t pads_ = 0;
  std::chrono::steady_clock::time_point shown_at_{};
  bool leave_hold_ = false;
  std::chrono::steady_clock::time_point leave_at_{};
  std::chrono::milliseconds leave_duration_{1000};
  /// When the ring appeared (the words' end) or, after a hold, when the hold
  /// ended (or the words' end, if that is later): the ring dims kMarkerDimAfter after this (marker_dim_opacity), and
  /// a hold shows at full opacity meanwhile.
  std::chrono::steady_clock::time_point ring_at_{};
  /// How long past its duration a hold with no cancel still shows (marked()).
  static constexpr std::chrono::milliseconds kLeaveHoldGrace{1000};
  /// The pointer (pointer_to): where, as fractions of the screen, and when the
  /// device last moved, clicked or scrolled; `pointer_shown_` stays false until
  /// the first mouse input and after a finger or a switch to another screen.
  /// The frame size turns a relative move's pixels into fractions; the video
  /// worker records it, and 1080p stands in until the first frame.
  double pointer_x_ = 0.5;
  double pointer_y_ = 0.5;
  bool pointer_shown_ = false;
  bool pointer_synced_ = false;
  /// The device's last move was absolute: on a touch screen that is a finger,
  /// so a click or scroll after it shows no pointer (ADR 0052).
  bool pointer_absolute_ = true;
  std::chrono::steady_clock::time_point pointer_at_{};
  int frame_width_ = 1920;
  int frame_height_ = 1080;
  float frame_scale_ = 1.0f; // Frame::scale of the last frame
  /// The last marked frame the video worker built, and what it was built from.
  /// A capture that did not change hands out the same buffer, so a still
  /// picture is marked once rather than copied 60 times a second; the encoder
  /// reads a frame and answers before it returns (encode_process.cpp), so this
  /// buffer is safe to refill. The video worker alone touches these, and
  /// `marked_from_` keeps the captured frame alive so its address cannot be
  /// reused under the comparison.
  std::shared_ptr<std::vector<std::uint8_t>> marked_frame_;
  std::shared_ptr<std::vector<std::uint8_t>> marked_from_;
  MarkerState marked_state_ = MarkerState::none;
  /// The progress frame the marked copy was built with, -1 for no hold.
  int marked_progress_ = -1;
  int marked_fade_ = -1;
  /// The ring's opacity the marked copy was drawn with (255 at full).
  int marked_dim_ = -1;
  /// The pointer's pixel the marked copy was drawn with, -1 for none.
  int marked_pointer_x_ = -1;
  int marked_pointer_y_ = -1;
  /// The device's own notice the marked copy was drawn with (NoticeReader::seq),
  /// 0 for none.
  std::uint64_t marked_notice_ = 0;
  int marked_height_ = 0;
  int marked_width_ = 0;
  int marked_stride_ = 0;
  /// The device's own screen's notices (ADR 0036): the toasts and prompts its
  /// overlay would have drawn on its screen, kept out of the picture so a guest
  /// that joined this screen never sees them, and blended into this stream
  /// alone. Always the stream's own screen, also while it shows another one.
  /// Empty when the stream has no screen socket (tests). Video worker only.
  std::optional<NoticeReader> notice_;
  /// What tap_at needs, published by the video worker after each poll() because
  /// NoticeReader and Marker are single-threaded: the menu's item boxes (and the
  /// frame size they were scaled to) and the ring's drawn box. Under
  /// marker_mutex_, which the control thread reads without touching either.
  std::vector<NoticeItem> menu_items_;
  int menu_width_ = 0;
  int menu_height_ = 0;
  bool ring_shown_ = false;
  int ring_width_ = 0;
  int ring_height_ = 0;
};

} // namespace couchdogs
