// Couchdogs' PipeWire capture (M6a Task 6). See capture.hpp for what it is.
//
// Ours, not copied: Wolf reached the same two streams through GStreamer's
// pipewiresrc elements, which ADR 0015 takes out of the server.
//
// Both captures look alike: a pw_thread_loop of their own, a context connected
// to the screen's daemon by socket path (the screen runs its own daemon, so the
// path is the only way to reach that screen's picture and audio), one input
// stream, and a copy of what the process callback is handed.

#include <capture.hpp>

#include <algorithm>
#include <atomic>
#include <array>
#include <cerrno>
#include <chrono>
#include <condition_variable>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <format>
#include <mutex>
#include <stdexcept>
#include <string_view>
#include <utility>

#include <helpers/logger.hpp>

#include <pipewire/pipewire.h>
#include <spa/param/audio/format-utils.h>
#include <spa/param/buffers.h>
#include <spa/param/video/format-utils.h>

namespace couchdogs {
namespace {

/// Opus at 48 kHz is what Moonlight sends, so there is nothing to resample.
constexpr int kAudioRate = 48000;

/// How much audio waits for the encoder before the oldest is dropped. Half a
/// second is far more than the encoder's queue needs, and it keeps a stalled
/// stream from growing this process's memory (the server container has 512 MB
/// for everything, see the plan's memory caps).
constexpr std::chrono::milliseconds kAudioRing{500};

/// How often a stream that is falling behind reports the samples it dropped. A
/// busy screen can drop for a while, and one line every few seconds is enough to
/// see it without turning the log into the slow part.
constexpr std::chrono::seconds kDropLogInterval{5};

/// The longest position array the audio format offers (Moonlight's ceiling).
constexpr int kMaxChannels = 8;

void init_pipewire() {
  // pw_init must run before any other PipeWire call in the process, and the two
  // captures can be started from two threads at once.
  static std::once_flag once;
  std::call_once(once, [] { pw_init(nullptr, nullptr); });
}

/// A thread loop with a context connected to one screen's daemon.
///
/// Teardown tolerates a half-built object: the constructors below throw when a
/// step fails, and a throwing constructor calls no destructor of its own, so
/// every failure path tears down what it built before it throws.
class Daemon {
public:
  Daemon(std::string_view name, const std::filesystem::path &socket) {
    init_pipewire();
    loop_ = pw_thread_loop_new(std::string(name).c_str(), nullptr);
    if (loop_ == nullptr) {
      throw std::runtime_error("pipewire: cannot create a thread loop");
    }
    context_ = pw_context_new(pw_thread_loop_get_loop(loop_), nullptr, 0);
    if (context_ == nullptr) {
      teardown();
      throw std::runtime_error("pipewire: cannot create a context");
    }
    // remote.name with a full path reaches a daemon whose socket is not in the
    // default runtime dir, which is the case for every screen of ours.
    auto *properties = pw_properties_new(PW_KEY_REMOTE_NAME, socket.c_str(), nullptr);
    if (properties == nullptr) {
      teardown();
      throw std::runtime_error("pipewire: cannot allocate properties");
    }
    // Ownership of properties passes to the call, also when it fails.
    core_ = pw_context_connect(context_, properties, 0);
    if (core_ == nullptr) {
      const auto error = errno;
      teardown();
      throw std::runtime_error(
          std::format("pipewire: cannot connect to {}: {}", socket.string(), std::strerror(error)));
    }
  }

  ~Daemon() { teardown(); }

  Daemon(const Daemon &) = delete;
  Daemon &operator=(const Daemon &) = delete;

  void start() {
    if (pw_thread_loop_start(loop_) < 0) {
      const auto error = errno;
      teardown();
      throw std::runtime_error(std::format("pipewire: cannot start the thread loop: {}", std::strerror(error)));
    }
    started_ = true;
  }

  /// Stops the loop, so no callback of the streams built on it is running when
  /// they are destroyed.
  void stop() noexcept {
    if (started_) {
      pw_thread_loop_stop(loop_);
      started_ = false;
    }
  }

  void teardown() noexcept {
    stop();
    if (core_ != nullptr) {
      pw_core_disconnect(core_);
      core_ = nullptr;
    }
    if (context_ != nullptr) {
      pw_context_destroy(context_);
      context_ = nullptr;
    }
    if (loop_ != nullptr) {
      pw_thread_loop_destroy(loop_);
      loop_ = nullptr;
    }
  }

  pw_core *core() const noexcept { return core_; }

  /// The thread loop, for locking around stream calls made from another thread:
  /// PipeWire's own `pw_loop_check` refuses a stream call from outside the
  /// loop's context.
  pw_thread_loop *loop() const noexcept { return loop_; }

private:
  pw_thread_loop *loop_ = nullptr;
  pw_context *context_ = nullptr;
  pw_core *core_ = nullptr;
  bool started_ = false;
};

/// Gamescope's own PipeWire keys (src/pipewire_gamescope.hpp in Gamescope):
/// a format key a consumer sets to the size it wants the capture shrunk to, and
/// a buffer meta where Gamescope writes the capture's width over the screen's.
constexpr uint32_t kGamescopeRequestedSize = 0x70000;
constexpr uint32_t kGamescopeSizeScaleMeta = 0x70000;

/// The format pod both captures send: an object of the named type carrying the
/// given values.
template <typename... Args>
const spa_pod *make_object(spa_pod_builder *builder, uint32_t type, uint32_t id, Args... args) {
  return static_cast<const spa_pod *>(spa_pod_builder_add_object(builder, type, id, args...));
}

/// The buffer types we can read: mapped system memory. No DMA-BUF, because this
/// GPU reports no DRM format modifiers, so the encoder could not import one; and
/// no MemId, which cannot be mapped at all.
const spa_pod *make_buffers_param(spa_pod_builder *builder) {
  return static_cast<const spa_pod *>(spa_pod_builder_add_object(
      builder,
      SPA_TYPE_OBJECT_ParamBuffers,
      SPA_PARAM_Buffers,
      SPA_PARAM_BUFFERS_dataType,
      SPA_POD_CHOICE_FLAGS_Int((1 << SPA_DATA_MemPtr) | (1 << SPA_DATA_MemFd))));
}

} // namespace

// --- Video -------------------------------------------------------------------

struct VideoCapture::Impl {
  Impl(std::filesystem::path socket, std::string node, int max_width, int max_height)
      : daemon("couchdogs-video", socket), node_(std::move(node)),
        requested_{static_cast<uint32_t>(std::max(0, max_width)), static_cast<uint32_t>(std::max(0, max_height))} {
    auto *properties = pw_properties_new(PW_KEY_MEDIA_TYPE,
                                         "Video",
                                         PW_KEY_MEDIA_CATEGORY,
                                         "Capture",
                                         PW_KEY_MEDIA_ROLE,
                                         "Screen",
                                         // A name of our own, so the node can be linked and
                                         // found by hand (pw-link, pw-cli) as well as by the
                                         // session manager.
                                         PW_KEY_NODE_NAME,
                                         "couchdogs-video",
                                         // The node Gamescope publishes its picture on, by name: the
                                         // object id changes whenever the screen restarts.
                                         PW_KEY_TARGET_OBJECT,
                                         node_.c_str(),
                                         nullptr);
    if (properties == nullptr) {
      daemon.teardown();
      throw std::runtime_error("pipewire: cannot allocate stream properties");
    }
    stream_ = pw_stream_new(daemon.core(), "couchdogs-video", properties);
    if (stream_ == nullptr) {
      daemon.teardown();
      throw std::runtime_error("pipewire: cannot create the video stream");
    }

    events_.version = PW_VERSION_STREAM_EVENTS;
    events_.state_changed = [](void *data, pw_stream_state old, pw_stream_state state, const char *error) {
      static_cast<Impl *>(data)->on_state_changed(old, state, error);
    };
    events_.param_changed = [](void *data, uint32_t id, const spa_pod *param) {
      static_cast<Impl *>(data)->on_param_changed(id, param);
    };
    events_.process = [](void *data) { static_cast<Impl *>(data)->on_process(); };
    pw_stream_add_listener(stream_, &hook_, &events_, this);

    connect_stream();
    daemon.start();
  }

  ~Impl() {
    // The loop first: after it stopped no process callback can touch the state
    // this object owns. Its lock is held across the teardown of the stream,
    // because PipeWire only accepts a stream call from the loop's context.
    daemon.stop();
    if (stream_ != nullptr) {
      pw_thread_loop_lock(daemon.loop());
      pw_stream_disconnect(stream_);
      pw_stream_destroy(stream_);
      pw_thread_loop_unlock(daemon.loop());
      stream_ = nullptr;
    }
    daemon.teardown();
  }

  std::optional<Frame> latest() {
    std::lock_guard lock(mutex_);
    return latest_;
  }

private:
  void connect_stream() {
    std::array<uint8_t, 1024> storage{};
    spa_pod_builder builder{};
    spa_pod_builder_init(&builder, storage.data(), storage.size());

    // The size is the screen's, not the client's: the encoder scales it (Task 7).
    // A range keeps a screen of any resolution working.
    spa_rectangle min_size{1, 1};
    spa_rectangle default_size{1920, 1080};
    spa_rectangle max_size{7680, 4320};
    const spa_pod *params[3] = {
        make_object(&builder,
                    SPA_TYPE_OBJECT_Format,
                    SPA_PARAM_EnumFormat,
                    SPA_FORMAT_mediaType,
                    SPA_POD_Id(SPA_MEDIA_TYPE_video),
                    SPA_FORMAT_mediaSubtype,
                    SPA_POD_Id(SPA_MEDIA_SUBTYPE_raw),
                    // BGRx is what Gamescope publishes; BGRA is offered because a
                    // translucent buffer is the same layout with an alpha byte.
                    SPA_FORMAT_VIDEO_format,
                    SPA_POD_CHOICE_ENUM_Id(2, SPA_VIDEO_FORMAT_BGRx, SPA_VIDEO_FORMAT_BGRA),
                    SPA_FORMAT_VIDEO_size,
                    SPA_POD_CHOICE_RANGE_Rectangle(&default_size, &min_size, &max_size),
                    // Gamescope only shrinks, and only when both are above 0;
                    // any other producer ignores a key it does not know.
                    kGamescopeRequestedSize,
                    SPA_POD_Rectangle(&requested_)),
        make_buffers_param(&builder),
        // PipeWire puts a meta into the buffers only when both ends list it,
        // so without this Gamescope's scale never arrives.
        make_object(&builder,
                    SPA_TYPE_OBJECT_ParamMeta,
                    SPA_PARAM_Meta,
                    SPA_PARAM_META_type,
                    SPA_POD_Id(kGamescopeSizeScaleMeta),
                    SPA_PARAM_META_size,
                    SPA_POD_Int(static_cast<int>(sizeof(float)))),
    };

    // AUTOCONNECT is what makes the session manager link this stream to the node
    // named above; MAP_BUFFERS maps the buffers into this process instead of
    // handing out DMA-BUFs.
    constexpr auto flags = static_cast<pw_stream_flags>(PW_STREAM_FLAG_MAP_BUFFERS | PW_STREAM_FLAG_AUTOCONNECT);
    if (pw_stream_connect(stream_, PW_DIRECTION_INPUT, PW_ID_ANY, flags, params, 3) < 0) {
      const auto error = errno;
      pw_stream_destroy(stream_);
      stream_ = nullptr;
      daemon.teardown();
      throw std::runtime_error(std::format("pipewire: cannot connect the video stream: {}", std::strerror(error)));
    }
  }

  void on_state_changed(pw_stream_state old, pw_stream_state state, const char *error) {
    // One line per connect or disconnect, never one per buffer: the stream sits
    // in STREAMING for as long as the screen draws.
    switch (state) {
    case PW_STREAM_STATE_ERROR:
      logs::log(logs::warning, "capture: video stream error: {}", error != nullptr ? error : "unknown");
      lost_.store(true, std::memory_order_release);
      break;
    case PW_STREAM_STATE_UNCONNECTED:
      if (old != PW_STREAM_STATE_CONNECTING) {
        logs::log(logs::info, "capture: video stream disconnected from node {}", node_);
        // The daemon went away (the screen's Gamescope exited): this stream never
        // reconnects by itself, so the stream builds a new capture.
        lost_.store(true, std::memory_order_release);
      }
      break;
    case PW_STREAM_STATE_PAUSED:
      if (old == PW_STREAM_STATE_CONNECTING) {
        logs::log(logs::info, "capture: video stream connected to node {}", node_);
      }
      break;
    case PW_STREAM_STATE_CONNECTING:
    case PW_STREAM_STATE_STREAMING:
      break;
    }
  }

  void on_param_changed(uint32_t id, const spa_pod *param) {
    if (id != SPA_PARAM_Format) {
      return;
    }
    if (param == nullptr) {
      logs::log(logs::info, "capture: video format cleared, node {}", node_);
      std::lock_guard lock(mutex_);
      format_known_ = false;
      return;
    }

    spa_video_info_raw info{};
    if (spa_format_video_raw_parse(param, &info) < 0) {
      note_skipped("a format that cannot be parsed");
      return;
    }
    uint32_t drm_format = 0;
    switch (info.format) {
    case SPA_VIDEO_FORMAT_BGRx:
      drm_format = kDrmFormatXrgb8888;
      break;
    case SPA_VIDEO_FORMAT_BGRA:
      drm_format = kDrmFormatArgb8888;
      break;
    default:
      note_skipped("a pixel format that is neither BGRx nor BGRA");
      return;
    }

    std::lock_guard lock(mutex_);
    width_ = static_cast<int>(info.size.width);
    height_ = static_cast<int>(info.size.height);
    drm_format_ = drm_format;
    format_known_ = true;
    logs::log(logs::info,
              "capture: video format {}x{} ({}) from node {}",
              width_,
              height_,
              drm_format == kDrmFormatXrgb8888 ? "BGRx" : "BGRA",
              node_);
  }

  void on_process() {
    // Only the newest buffer is copied: the picture a client wants is the last
    // one, and copying a burst of them would cost time for nothing.
    pw_buffer *newest = nullptr;
    while (auto *buffer = pw_stream_dequeue_buffer(stream_)) {
      if (newest != nullptr) {
        pw_stream_queue_buffer(stream_, newest);
      }
      newest = buffer;
    }
    if (newest == nullptr) {
      return;
    }
    copy_frame(newest);
    pw_stream_queue_buffer(stream_, newest);
  }

  void copy_frame(const pw_buffer *buffer) {
    const auto *spa_buffer = buffer->buffer;
    if (spa_buffer == nullptr || spa_buffer->n_datas == 0) {
      return;
    }
    const auto &plane = spa_buffer->datas[0];
    if (plane.data == nullptr || plane.chunk == nullptr) {
      return;
    }
    const auto offset = static_cast<std::size_t>(plane.chunk->offset);
    const auto size = static_cast<std::size_t>(plane.chunk->size);
    if (size == 0) {
      // An allocated buffer the screen has drawn nothing into yet.
      return;
    }
    if (offset > plane.maxsize || size > plane.maxsize - offset) {
      note_skipped("a chunk outside its buffer");
      return;
    }

    int width = 0;
    int height = 0;
    uint32_t drm_format = 0;
    {
      std::lock_guard lock(mutex_);
      if (!format_known_) {
        return;
      }
      width = width_;
      height = height_;
      drm_format = drm_format_;
    }

    int stride = plane.chunk->stride;
    if (stride == 0) {
      // A producer that leaves the stride to the consumer: four bytes per pixel.
      stride = width * 4;
    }
    if (stride < 0) {
      note_skipped("a bottom-up buffer (negative stride)");
      return;
    }
    if (size < static_cast<std::size_t>(stride) * static_cast<std::size_t>(height)) {
      // The encoder reads a whole frame from that stride, so a short chunk would
      // have it read past the buffer.
      note_skipped("a chunk smaller than a whole frame");
      return;
    }

    auto data = std::make_shared<std::vector<uint8_t>>(size);
    std::memcpy(data->data(), static_cast<const uint8_t *>(plane.data) + offset, size);

    Frame frame;
    frame.width = width;
    frame.height = height;
    frame.stride = stride;
    frame.drm_format = drm_format;
    frame.data = std::move(data);
    frame.at = std::chrono::steady_clock::now();
    const auto *scale = static_cast<const float *>(spa_buffer_find_meta_data(spa_buffer, kGamescopeSizeScaleMeta, sizeof(float)));
    if (scale != nullptr && *scale > 0.0f && *scale <= 1.0f) {
      frame.scale = *scale;
    }

    std::lock_guard lock(mutex_);
    latest_ = std::move(frame);
  }

  /// A buffered frame is skipped for a reason the log should say once, not once
  /// per buffer: a screen that keeps sending the same unusable buffer would
  /// otherwise fill the log at its frame rate.
  void note_skipped(std::string_view reason) {
    if (skipped_reason_ == reason) {
      return;
    }
    skipped_reason_ = reason;
    logs::log(logs::warning, "capture: video buffer skipped: {}", reason);
  }

public:
  bool lost() const { return lost_.load(std::memory_order_acquire); }

private:

  Daemon daemon;
  std::string node_;
  pw_stream *stream_ = nullptr;
  pw_stream_events events_{};
  spa_hook hook_{};

  std::mutex mutex_;
  std::optional<Frame> latest_;
  std::atomic<bool> lost_{false};
  bool format_known_ = false;
  int width_ = 0;
  int height_ = 0;
  uint32_t drm_format_ = 0;
  std::string skipped_reason_;
  spa_rectangle requested_{};
};

VideoCapture::VideoCapture(std::filesystem::path pipewire_socket, std::string node_name, int max_width, int max_height)
    : impl_(std::make_unique<Impl>(std::move(pipewire_socket), std::move(node_name), max_width, max_height)) {}

VideoCapture::~VideoCapture() = default;

std::optional<Frame> VideoCapture::latest() { return impl_->latest(); }

bool VideoCapture::lost() const { return impl_->lost(); }

// --- Audio -------------------------------------------------------------------

struct AudioCapture::Impl {
  Impl(std::filesystem::path socket, int channels) : daemon("couchdogs-audio", socket), channels_(channels) {
    if (channels_ <= 0 || channels_ > kMaxChannels) {
      daemon.teardown();
      throw std::invalid_argument(std::format("audio capture: {} channels, 1 to {} supported", channels_, kMaxChannels));
    }
    // A ring of kAudioRing, in samples: the reader drops the oldest when it falls
    // behind, so this is also the audio's worst-case latency.
    ring_.resize(static_cast<std::size_t>(kAudioRate) * static_cast<std::size_t>(channels_) *
                 static_cast<std::size_t>(kAudioRing.count()) / 1000);

    auto *properties = pw_properties_new(PW_KEY_MEDIA_TYPE,
                                         "Audio",
                                         PW_KEY_MEDIA_CATEGORY,
                                         "Capture",
                                         PW_KEY_MEDIA_ROLE,
                                         "Music",
                                         // A name of our own, so the node can be linked and
                                         // found by hand as well as by the session manager.
                                         PW_KEY_NODE_NAME,
                                         "couchdogs-audio",
                                         // The monitor of the default sink, which is what the
                                         // screen (and so the client) hears, not a microphone.
                                         PW_KEY_STREAM_CAPTURE_SINK,
                                         "true",
                                         // 240 frames at 48 kHz, the 5 ms Opus frame Moonlight
                                         // sends, as a hint to the graph's quantum.
                                         PW_KEY_NODE_LATENCY,
                                         "240/48000",
                                         nullptr);
    if (properties == nullptr) {
      daemon.teardown();
      throw std::runtime_error("pipewire: cannot allocate stream properties");
    }
    stream_ = pw_stream_new(daemon.core(), "couchdogs-audio", properties);
    if (stream_ == nullptr) {
      daemon.teardown();
      throw std::runtime_error("pipewire: cannot create the audio stream");
    }

    events_.version = PW_VERSION_STREAM_EVENTS;
    events_.state_changed = [](void *data, pw_stream_state old, pw_stream_state state, const char *error) {
      static_cast<Impl *>(data)->on_state_changed(old, state, error);
    };
    events_.param_changed = [](void *data, uint32_t id, const spa_pod *param) {
      static_cast<Impl *>(data)->on_param_changed(id, param);
    };
    events_.process = [](void *data) { static_cast<Impl *>(data)->on_process(); };
    pw_stream_add_listener(stream_, &hook_, &events_, this);

    connect_stream();
    daemon.start();
  }

  ~Impl() {
    daemon.stop();
    if (stream_ != nullptr) {
      // Locked for the same reason as the video capture's: the stream belongs to
      // the loop's context.
      pw_thread_loop_lock(daemon.loop());
      pw_stream_disconnect(stream_);
      pw_stream_destroy(stream_);
      pw_thread_loop_unlock(daemon.loop());
      stream_ = nullptr;
    }
    daemon.teardown();
  }

  bool read(std::span<int16_t> out, std::chrono::milliseconds timeout) {
    if (out.size() > ring_.size()) {
      // Waiting for more than the ring can ever hold would block for good.
      throw std::invalid_argument(std::format("audio capture: asked for {} samples, the ring holds {}",
                                              out.size(),
                                              ring_.size()));
    }

    std::unique_lock lock(mutex_);
    const auto filled = [this, &out] { return size_ >= out.size(); };
    if (!ready_.wait_until(lock, std::chrono::steady_clock::now() + timeout, filled)) {
      // Nothing is consumed: the samples that did arrive stay for the next call,
      // so a late read never leaves a gap in the stream.
      return false;
    }

    const auto before_wrap = std::min(out.size(), ring_.size() - read_);
    std::memcpy(out.data(), ring_.data() + read_, before_wrap * sizeof(int16_t));
    std::memcpy(out.data() + before_wrap, ring_.data(), (out.size() - before_wrap) * sizeof(int16_t));
    read_ = (read_ + out.size()) % ring_.size();
    size_ -= out.size();
    return true;
  }

private:
  void connect_stream() {
    std::array<uint8_t, 1024> storage{};
    spa_pod_builder builder{};
    spa_pod_builder_init(&builder, storage.data(), storage.size());

    // The monitor's layout follows the sink's, and nothing here cares which
    // speaker is which, so every position is unknown.
    std::array<uint32_t, kMaxChannels> positions{};
    positions.fill(SPA_AUDIO_CHANNEL_UNKNOWN);

    const spa_pod *params[2] = {
        make_object(&builder,
                    SPA_TYPE_OBJECT_Format,
                    SPA_PARAM_EnumFormat,
                    SPA_FORMAT_mediaType,
                    SPA_POD_Id(SPA_MEDIA_TYPE_audio),
                    SPA_FORMAT_mediaSubtype,
                    SPA_POD_Id(SPA_MEDIA_SUBTYPE_raw),
                    // S16 interleaved only: the encoder takes these samples as they
                    // are, and a float stream would be read as noise.
                    SPA_FORMAT_AUDIO_format,
                    SPA_POD_Id(SPA_AUDIO_FORMAT_S16),
                    SPA_FORMAT_AUDIO_rate,
                    SPA_POD_Int(kAudioRate),
                    SPA_FORMAT_AUDIO_channels,
                    SPA_POD_Int(channels_),
                    SPA_FORMAT_AUDIO_position,
                    SPA_POD_Array(sizeof(uint32_t), SPA_TYPE_Id, channels_, positions.data())),
        make_buffers_param(&builder),
    };

    // AUTOCONNECT with stream.capture.sink links this stream to the default
    // sink's monitor through the session manager.
    constexpr auto flags = static_cast<pw_stream_flags>(PW_STREAM_FLAG_MAP_BUFFERS | PW_STREAM_FLAG_AUTOCONNECT);
    if (pw_stream_connect(stream_, PW_DIRECTION_INPUT, PW_ID_ANY, flags, params, 2) < 0) {
      const auto error = errno;
      pw_stream_destroy(stream_);
      stream_ = nullptr;
      daemon.teardown();
      throw std::runtime_error(std::format("pipewire: cannot connect the audio stream: {}", std::strerror(error)));
    }
  }

  void on_state_changed(pw_stream_state old, pw_stream_state state, const char *error) {
    switch (state) {
    case PW_STREAM_STATE_ERROR:
      logs::log(logs::warning, "capture: audio stream error: {}", error != nullptr ? error : "unknown");
      lost_.store(true, std::memory_order_release);
      break;
    case PW_STREAM_STATE_UNCONNECTED:
      if (old != PW_STREAM_STATE_CONNECTING) {
        logs::log(logs::info, "capture: audio stream disconnected from the default sink");
        lost_.store(true, std::memory_order_release);
      }
      break;
    case PW_STREAM_STATE_PAUSED:
      if (old == PW_STREAM_STATE_CONNECTING) {
        logs::log(logs::info, "capture: audio stream connected to the default sink's monitor");
      }
      break;
    case PW_STREAM_STATE_CONNECTING:
    case PW_STREAM_STATE_STREAMING:
      break;
    }
  }

  void on_param_changed(uint32_t id, const spa_pod *param) {
    if (id != SPA_PARAM_Format) {
      return;
    }
    // A cleared format (a disconnect) means no samples can be read correctly.
    if (param == nullptr) {
      format_ok_ = false;
      return;
    }
    spa_audio_info_raw info{};
    if (spa_format_audio_raw_parse(param, &info) < 0) {
      format_ok_ = false;
      note_skipped("a format that cannot be parsed");
      return;
    }
    // S16 in host byte order is what was offered (they are the same thing on this
    // architecture), in the channel count the caller asked for: anything else
    // would be read as noise, so say so once and deliver nothing rather than
    // noise.
    format_ok_ = info.format == SPA_AUDIO_FORMAT_S16 && info.channels == static_cast<uint32_t>(channels_);
    if (!format_ok_) {
      note_skipped(std::format("a format that is not S16 in {} channels (got {} in {})",
                               channels_,
                               static_cast<int>(info.format),
                               info.channels));
      return;
    }
    logs::log(logs::info, "capture: audio format {} Hz, {} channels", info.rate, info.channels);
  }

  void on_process() {
    // Every dequeued buffer, in order, appended to the ring. Audio is a stream,
    // not a picture: a buffer that arrived while the loop thread was late is
    // still part of the sound, and skipping it (which the video capture does on
    // purpose, because only the newest picture matters) is an audible click at
    // exactly the moment the machine is busy.
    while (auto *buffer = pw_stream_dequeue_buffer(stream_)) {
      append_buffer(buffer);
      pw_stream_queue_buffer(stream_, buffer);
    }
  }

  void append_buffer(const pw_buffer *buffer) {
    if (!format_ok_) {
      return;
    }
    const auto *spa_buffer = buffer->buffer;
    if (spa_buffer == nullptr || spa_buffer->n_datas == 0) {
      return;
    }
    const auto &plane = spa_buffer->datas[0];
    if (plane.data == nullptr || plane.chunk == nullptr) {
      return;
    }
    const auto offset = static_cast<std::size_t>(plane.chunk->offset);
    // A partial sample at the end of a chunk is not playable; drop the byte.
    const auto size = static_cast<std::size_t>(plane.chunk->size) & ~std::size_t{1};
    if (size == 0) {
      return;
    }
    if (offset > plane.maxsize || size > plane.maxsize - offset) {
      note_skipped("a chunk outside its buffer");
      return;
    }

    // Copied through an int16 buffer so the samples are read aligned: the chunk
    // offset is not guaranteed to be a multiple of two.
    scratch_.resize(size / sizeof(int16_t));
    std::memcpy(scratch_.data(), static_cast<const uint8_t *>(plane.data) + offset, size);
    push(scratch_.data(), scratch_.size());
  }

  /// Appends samples to the ring, dropping the oldest when the reader is behind.
  void push(const int16_t *samples, std::size_t count) {
    std::lock_guard lock(mutex_);
    if (count > ring_.size()) {
      samples += count - ring_.size();
      count = ring_.size();
    }
    if (size_ + count > ring_.size()) {
      const auto dropped = size_ + count - ring_.size();
      read_ = (read_ + dropped) % ring_.size();
      size_ -= dropped;
      dropped_samples_ += dropped;
      // The stream has to stay near real time, so the oldest samples go. The
      // count is the only thing logged and at most once every few seconds, never
      // the samples: a burst of warnings would cost more than the drop did.
      const auto now = std::chrono::steady_clock::now();
      if (now - last_drop_log_ >= kDropLogInterval) {
        logs::log(logs::warning,
                  "capture: audio reader fell behind, {} samples dropped ({} s since the last report)",
                  dropped_samples_,
                  std::chrono::duration_cast<std::chrono::seconds>(now - last_drop_log_).count());
        dropped_samples_ = 0;
        last_drop_log_ = now;
      }
    }
    const auto write = (read_ + size_) % ring_.size();
    const auto before_wrap = std::min(count, ring_.size() - write);
    std::memcpy(ring_.data() + write, samples, before_wrap * sizeof(int16_t));
    std::memcpy(ring_.data(), samples + before_wrap, (count - before_wrap) * sizeof(int16_t));
    size_ += count;
    ready_.notify_all();
  }

  void note_skipped(std::string_view reason) {
    if (skipped_reason_ == reason) {
      return;
    }
    skipped_reason_ = reason;
    logs::log(logs::warning, "capture: audio buffer skipped: {}", reason);
  }

public:
  bool lost() const { return lost_.load(std::memory_order_acquire); }

private:

  Daemon daemon;
  int channels_ = 0;
  pw_stream *stream_ = nullptr;
  pw_stream_events events_{};
  spa_hook hook_{};

  std::mutex mutex_;
  std::condition_variable ready_;
  std::atomic<bool> lost_{false};
  /// Interleaved samples, written at (read_ + size_) % ring_.size().
  std::vector<int16_t> ring_;
  std::size_t read_ = 0;
  std::size_t size_ = 0;
  /// Whether the negotiated format is the S16 interleaved one the samples are read as.
  bool format_ok_ = false;
  /// Samples dropped since the last drop report, and when that report was made.
  std::size_t dropped_samples_ = 0;
  std::chrono::steady_clock::time_point last_drop_log_ = std::chrono::steady_clock::now();
  std::string skipped_reason_;
  /// The process callback's own copy of a chunk, so a buffer costs no allocation.
  std::vector<int16_t> scratch_;
};

AudioCapture::AudioCapture(std::filesystem::path pipewire_socket, int channels)
    : impl_(std::make_unique<Impl>(std::move(pipewire_socket), channels)) {}

AudioCapture::~AudioCapture() = default;

bool AudioCapture::lost() const { return impl_->lost(); }

bool AudioCapture::read(std::span<int16_t> out, std::chrono::milliseconds timeout) {
  return impl_->read(out, timeout);
}

} // namespace couchdogs
