// Couchdogs' session layer (M6a Task 8). See session_manager.hpp for what it is
// and why it is ours rather than Wolf's event-driven version.

#include <session_manager.hpp>
#include <state.hpp>

#include <algorithm>
#include <format>
#include <random>
#include <stdexcept>
#include <utility>
#include <vector>

#include <helpers/logger.hpp>

namespace couchdogs {
namespace {

using udp = boost::asio::ip::udp;

/// Wolf's offset from BASE_PORT for RTSP (rtsp/servers.cpp at dfbcda0): the url a
/// launch answers with points there.
constexpr int kRtspOffset = 21;

/// 16 printable ASCII bytes (33..126). They travel in an RTSP header value
/// (X-SS-Ping-Payload), so a CR, LF or NUL would end or corrupt that reply.
std::array<std::uint8_t, 16> random_ping_payload() {
  std::random_device source;
  std::uniform_int_distribution<int> printable(33, 126);
  std::array<std::uint8_t, 16> payload{};
  for (auto &byte : payload) {
    byte = static_cast<std::uint8_t>(printable(source));
  }
  return payload;
}

/// Moonlight's ENet connect data, which Task 9 matches the control connection on.
std::uint32_t random_connect_data() { return static_cast<std::uint32_t>(std::random_device{}()); }

} // namespace

SessionManager::SessionManager(Settings settings, RunnerClient &runner, StreamFactory factory)
    : settings_(std::move(settings)),
      runner_(runner),
      factory_(std::move(factory)),
      ports_(settings_.video_port.value_or(settings_.base_port + 111),
             settings_.audio_port.value_or(settings_.base_port + 211)) {}

SessionManager::~SessionManager() {
  stop_all();
  ports_.stop();
}

void SessionManager::start() {
  ports_.start([this](RtpChannel channel, const udp::endpoint &sender, std::span<const std::uint8_t> payload) {
    on_ping(channel, sender, payload);
  });
  // The screen worker also starts when the keepalive is off: it is where a
  // disconnect's release runs.
  worker_thread_ = std::thread([this] { screen_worker(); });
}

void SessionManager::stop_all() {
  {
    std::lock_guard lock(worker_mutex_);
    worker_stop_ = true;
  }
  worker_cv_.notify_all();

  std::vector<std::shared_ptr<Launch>> launches;
  {
    std::lock_guard lock(mutex_);
    for (auto &[device, launch] : launches_) {
      launches.push_back(std::move(launch));
    }
    launches_.clear();
  }
  // No release_screen here: the screens and the apps in them outlive a server
  // restart, and Task 10 stops an unused screen on its own timer.
  for (auto &launch : launches) {
    if (launch->stream) {
      launch->stream->stop();
    }
  }
  // After the streams stopped, so a client hears the termination while nothing
  // is still sending it frames.
  for (const auto &launch : launches) {
    ended(launch);
  }

  // Last, so the streams above stop at once even when a keepalive is in flight: a
  // worker inside a runner call cannot be interrupted, and the runner client's
  // timeout bounds this join, the same window a launch handler has at shutdown.
  if (worker_thread_.joinable()) {
    worker_thread_.join();
  }
  // Streams a leave or cancel retired that the worker did not get to: they still
  // send on ports_, which the destructor stops next.
  std::deque<std::shared_ptr<Stream>> retired;
  {
    std::lock_guard lock(worker_mutex_);
    retired.swap(retired_streams_);
  }
  for (auto &stream : retired) {
    stream->stop();
  }
}

std::string SessionManager::launch(const LaunchRequest &request) {
  // One launch at a time for this device, and only this device: a second launch for
  // the same device waits for the first (its old stream is stopped before the new
  // one starts), while another device launches in parallel.
  const auto device_lock = launch_lock(request.device);
  std::lock_guard serial(*device_lock);

  // The device's old stream ends first, but its screen stays: this is the
  // handheld that dropped Wi-Fi and launched again, and the app in the screen
  // keeps running (review focus 1).
  if (auto previous = take(request.device)) {
    if (previous->stream) {
      previous->stream->stop();
    }
    // The old launch's control peer gets Moonlight's termination packet and
    // padd releases its pads, so a relaunch never leaves the old peer's pads held
    // in the app the new stream is about to show.
    ended(previous);
  }

  // Outside the member lock: up to 30 s on a cold screen, and pings for other
  // devices keep arriving while it runs.
  auto screen = runner_.open_screen(request.device, request.width, request.height, request.fps, request.name);

  auto launch = std::make_shared<Launch>();
  launch->device = request.device;
  launch->name = request.name;
  launch->client_ip = normalize_peer_ip(request.client_ip);
  launch->ping_payload = random_ping_payload();
  launch->connect_data = random_connect_data();
  launch->aes_key = request.aes_key;
  launch->aes_key_id = request.aes_key_id;
  launch->width = request.width;
  launch->height = request.height;
  launch->fps = request.fps;
  launch->screen = std::move(screen);
  launch->screen_socket = launch->screen.pipewire_socket;

  {
    std::lock_guard lock(mutex_);
    launches_[request.device] = std::move(launch);
  }

  // Wolf's sessionUrl0: the address the client reached us on, and RTSP's port.
  // A client on the LAN cannot use 127.0.0.1 or the address it dialled by name.
  return std::format("rtsp://{}:{}", normalize_peer_ip(request.server_ip), settings_.base_port + kRtspOffset);
}

void SessionManager::cancel(const std::string &device) {
  // Wait for a launch of this device that is still in the runner: a client that
  // backs out of Moonlight during a cold screen start must have that launch
  // cleaned up, not return before it exists (which would leave the screen to the
  // runner's idle timer and a launch record nobody can match). Same lock order as
  // launch(): the device lock, then the member lock.
  const auto device_lock = launch_lock(device);
  std::lock_guard serial(*device_lock);

  auto launch = take(device);
  if (!launch) {
    return;
  }
  // Not joined here: the client waits for this answer (ADR 0016).
  if (launch->stream) {
    retire(std::move(launch->stream));
  }
  ended(launch);
  release_screen(device);
}

void SessionManager::disconnected(const std::string &device, std::uint32_t connect_data) {
  // The device's own launch lock first, like launch() and cancel(): a release must
  // never overlap a launch for the same device, or the release's idle deadline and
  // the launch's open_screen race and one of them loses.
  const auto device_lock = launch_lock(device);
  std::lock_guard serial(*device_lock);

  std::shared_ptr<Stream> stream;
  {
    std::lock_guard lock(mutex_);
    const auto it = launches_.find(device);
    // Not this launch: our relaunch took it (a newer peer's connect data is the
    // current one), cancel removed it, or this peer already left.
    if (it == launches_.end() || it->second->connect_data != connect_data || it->second->left) {
      return;
    }
    it->second->left = true;
    stream = std::move(it->second->stream);
  }

  // Not joined here: this runs on the control channel's single ENet thread, and a
  // stream recovering its screen can be inside a runner call (ADR 0016).
  if (stream) {
    retire(std::move(stream));
  }
  logs::log(logs::info, "[session {}] the device left, stopping its stream and releasing its screen", device);

  // The runner call goes to the screen worker: this runs on the control channel's
  // single ENet thread, and a runner that is restarting would otherwise freeze
  // every other device's pads for its timeout.
  {
    std::lock_guard lock(worker_mutex_);
    const auto known = std::find(pending_releases_.begin(), pending_releases_.end(), device);
    if (known == pending_releases_.end()) {
      pending_releases_.push_back(device);
    }
  }
  worker_cv_.notify_one();
}

bool SessionManager::running(const std::string &device) {
  std::lock_guard lock(mutex_);
  return launches_.contains(device);
}

bool SessionManager::streaming(const std::string &device) {
  std::lock_guard lock(mutex_);
  const auto it = launches_.find(device);
  return it != launches_.end() && it->second->stream != nullptr && !it->second->stream->failed();
}

std::optional<Rtsp::RtspTarget> SessionManager::target_for_ip(const std::string &client_ip) const {
  const auto address = normalize_peer_ip(client_ip);
  std::lock_guard lock(mutex_);
  for (const auto &[device, launch] : launches_) {
    if (launch->client_ip == address) {
      return Rtsp::RtspTarget{launch->device, launch->ping_payload, launch->connect_data};
    }
  }
  return std::nullopt;
}

Rtsp::DeviceForIp SessionManager::device_for_ip() {
  return [this](const std::string &client_ip) { return target_for_ip(client_ip); };
}

void SessionManager::announce(const std::string &device, const StreamConfig &config) {
  std::shared_ptr<Launch> launch;
  std::shared_ptr<Stream> previous;
  {
    std::lock_guard lock(mutex_);
    const auto it = launches_.find(device);
    if (it == launches_.end()) {
      throw std::runtime_error("no launch for " + device);
    }
    launch = it->second;
    previous = std::move(launch->stream);
  }

  // Stop the previous stream before the replacement can send: a client must never
  // receive two streams, which is what a duplicate ANNOUNCE would otherwise do.
  if (previous) {
    previous->stop();
  }

  auto stream = std::make_shared<Stream>(stream_settings(*launch, config), ports_, factory_);
  stream->start();

  {
    std::lock_guard lock(mutex_);
    const auto it = launches_.find(device);
    if (it == launches_.end() || it->second != launch) {
      // The device relaunched while this ANNOUNCE was starting its captures: the
      // newer launch owns the stream, so this one ends instead of running beside
      // it.
      stream->stop();
      return;
    }
    launch->stream = stream;
    // The device is streaming again: a later leave must release the screen again.
    launch->left = false;
  }

  logs::log(logs::info,
            "[session {}] streaming {} at {}x{}x{}",
            device,
            config.codec == Codec::HEVC ? "HEVC" : "H.264",
            config.width,
            config.height,
            config.fps);
}

std::shared_ptr<SessionManager::Launch> SessionManager::take(const std::string &device) {
  std::lock_guard lock(mutex_);
  const auto it = launches_.find(device);
  if (it == launches_.end()) {
    return nullptr;
  }
  auto launch = it->second;
  launches_.erase(it);
  return launch;
}

void SessionManager::on_launch_ended(OnLaunchEnded handler) {
  std::lock_guard lock(handler_mutex_);
  on_launch_ended_ = std::move(handler);
}

void SessionManager::ended(const std::shared_ptr<Launch> &launch) {
  OnLaunchEnded handler;
  {
    std::lock_guard lock(handler_mutex_);
    handler = on_launch_ended_;
  }
  if (handler) {
    handler(launch->device, launch->connect_data);
  }
}

std::optional<SessionManager::ControlTarget> SessionManager::control_target(std::uint32_t connect_data) const {
  std::lock_guard lock(mutex_);
  for (const auto &[device, launch] : launches_) {
    if (launch->connect_data == connect_data) {
      return ControlTarget{launch->device, launch->aes_key, launch->stream, launch->screen_socket};
    }
  }
  return std::nullopt;
}

std::shared_ptr<std::mutex> SessionManager::launch_lock(const std::string &device) {
  std::lock_guard lock(launch_locks_mutex_);
  auto &entry = launch_locks_[device];
  if (!entry) {
    entry = std::make_shared<std::mutex>();
  }
  return entry;
}

void SessionManager::on_ping(RtpChannel channel, const udp::endpoint &sender, std::span<const std::uint8_t> payload) {
  const auto sender_ip = normalize_peer_ip(sender.address().to_string());
  std::shared_ptr<Stream> stream;
  {
    std::lock_guard lock(mutex_);

    std::shared_ptr<Launch> matched;
    if (payload.size() >= 16) {
      // Moonlight echoes the 16 bytes SETUP gave it (moonlight::SS_PING carries
      // them, then a sequence number). Only that launch's stream may start: a
      // client on another device, or an old launch after a relaunch, gets
      // nothing.
      for (const auto &[device, launch] : launches_) {
        if (std::equal(launch->ping_payload.begin(), launch->ping_payload.end(), payload.begin())) {
          matched = launch;
          break;
        }
      }
      if (!matched) {
        logs::log(logs::debug, "[rtp] a ping with a payload no launch owns, ignoring it");
        return;
      }
    } else if (payload.size() == 4) {
      // Wolf's legacy ping, a client that sends none: match the one stream from
      // this address that is still waiting for this channel. With two waiting
      // (a second screen on the same NAT address) there is no way to tell them
      // apart, so neither starts.
      for (const auto &[device, launch] : launches_) {
        if (launch->client_ip != sender_ip || !launch->stream || !launch->stream->waiting(channel)) {
          continue;
        }
        if (matched) {
          logs::log(logs::warning,
                    "[rtp] a legacy ping from {} could belong to two streams, ignoring it",
                    sender_ip);
          return;
        }
        matched = launch;
      }
      if (!matched) {
        return;
      }
    } else {
      // Neither Moonlight's ping nor Wolf's legacy one: nothing to match.
      return;
    }
    stream = matched->stream;
  }

  if (stream) {
    // The sender's address and port become this channel's destination (Wolf's
    // ping event carried the same pair).
    stream->on_ping(channel, sender);
  }
}

StreamSettings SessionManager::stream_settings(const Launch &launch, const StreamConfig &config) const {
  StreamSettings settings;
  settings.device = launch.device;
  settings.config = config;
  settings.aes_key = launch.aes_key;
  settings.aes_key_id = launch.aes_key_id;
  settings.pipewire_socket = launch.screen.pipewire_socket;
  settings.screen_node = settings_.screen_node;
  settings.render_node = settings_.render_node;
  settings.backend = settings_.backend;
  // The PIN card's kind is the name (ADR 0029): a phone's finger draws no
  // pointer (ADR 0052).
  settings.touch_screen = touch_device_name(launch.name);
  // A screen whose Gamescope died (a GPU reset takes it down) is started again
  // by the runner's open_screen, at the same socket path (ADR 0016). No device
  // lock here: cancel holds it while it joins this stream's threads.
  settings.reopen_screen = [&runner = runner_, device = launch.device, width = launch.width,
                            height = launch.height, fps = launch.fps, name = launch.name] {
    runner.open_screen(device, width, height, fps, name);
  };
  return settings;
}

void SessionManager::release_screen(const std::string &device) {
  try {
    runner_.release_screen(device);
  } catch (const std::exception &error) {
    // The client is gone either way; an unreachable runner must not turn a cancel
    // into a 500, and its own idle timer stops an unused screen later anyway.
    logs::log(logs::warning, "[session {}] the runner did not release the screen: {}", device, error.what());
  }
}

void SessionManager::retire(std::shared_ptr<Stream> stream) {
  stream->request_stop();
  {
    std::lock_guard lock(worker_mutex_);
    retired_streams_.push_back(std::move(stream));
  }
  worker_cv_.notify_one();
}

void SessionManager::screen_worker() {
  using Clock = std::chrono::steady_clock;
  const auto keepalive = settings_.screen_keepalive;
  const auto poll = settings_.source_poll;
  // Each periodic job has its own deadline; the thread sleeps until the nearer
  // one (or a queued stop or release).
  auto next_keepalive = keepalive.count() > 0 ? Clock::now() + keepalive : Clock::time_point::max();
  auto next_poll = poll.count() > 0 ? Clock::now() + poll : Clock::time_point::max();
  std::unique_lock lock(worker_mutex_);
  const auto queued = [this] {
    return worker_stop_ || !retired_streams_.empty() || !pending_releases_.empty();
  };
  while (!worker_stop_) {
    if (!retired_streams_.empty()) {
      auto stream = std::move(retired_streams_.front());
      retired_streams_.pop_front();
      lock.unlock();
      stream->stop();
      stream.reset();
      lock.lock();
      continue;
    }
    if (!pending_releases_.empty()) {
      const auto device = pending_releases_.front();
      pending_releases_.pop_front();
      lock.unlock();
      release_screen(device);
      lock.lock();
      continue;
    }
    const auto deadline = std::min(next_keepalive, next_poll);
    if (deadline == Clock::time_point::max()) {
      // Both periodic jobs are off: only a release wakes this thread.
      worker_cv_.wait(lock, queued);
      continue;
    }
    if (worker_cv_.wait_until(lock, deadline, queued)) {
      continue;
    }
    const auto now = Clock::now();
    const bool run_keepalive = now >= next_keepalive;
    const bool run_poll = now >= next_poll;
    lock.unlock();
    if (run_keepalive) {
      keepalive_once();
      next_keepalive = Clock::now() + keepalive;
    }
    if (run_poll) {
      poll_sources_once();
      next_poll = Clock::now() + poll;
    }
    lock.lock();
  }
}

void SessionManager::keepalive_once() {
  struct Running {
    std::string device;
    int width = 0;
    int height = 0;
    int fps = 0;
    std::string name;
  };

  std::vector<Running> running;
  {
    std::lock_guard lock(mutex_);
    for (const auto &[device, launch] : launches_) {
      if (launch->stream && !launch->stream->failed()) {
        running.push_back({device, launch->width, launch->height, launch->fps, launch->name});
      }
    }
  }

  for (const auto &entry : running) {
    // The same lock launch() and cancel() take: a keepalive must not re-open (and
    // so clear the idle deadline of) a screen that a cancel or a disconnect just
    // released, or the two race and the screen stays up with nobody watching.
    const auto device_lock = launch_lock(entry.device);
    std::lock_guard serial(*device_lock);

    bool was_failing = false;
    {
      std::lock_guard lock(mutex_);
      const auto it = launches_.find(entry.device);
      if (it == launches_.end() || !it->second->stream || it->second->stream->failed()) {
        continue; // cancelled or disconnected while this thread was waiting here
      }
      was_failing = it->second->keepalive_failed;
    }

    std::optional<std::string> failure;
    try {
      runner_.open_screen(entry.device, entry.width, entry.height, entry.fps, entry.name);
    } catch (const std::exception &error) {
      // Never fatal: the stream keeps running on the screen it already captured.
      failure = error.what();
    }

    {
      std::lock_guard lock(mutex_);
      const auto it = launches_.find(entry.device);
      if (it != launches_.end()) {
        it->second->keepalive_failed = failure.has_value();
      }
    }
    // One line per failing streak, not one per attempt: a runner that is down for
    // a rollout must not fill the log every five minutes.
    if (failure && !was_failing) {
      logs::log(logs::warning,
                "[session {}] the screen keepalive failed, the stream keeps running: {}",
                entry.device, *failure);
    } else if (!failure && was_failing) {
      logs::log(logs::info, "[session {}] the screen keepalive reaches the runner again", entry.device);
    }
  }
}

void SessionManager::set_hold(const std::string &device, bool down,
                             std::chrono::milliseconds duration) {
  std::shared_ptr<Stream> stream;
  {
    std::lock_guard lock(mutex_);
    const auto it = launches_.find(device);
    if (it == launches_.end()) {
      return; // no launch: there is no stream to draw into
    }
    stream = it->second->stream;
  }
  // The stream has its own lock; a hold that arrives while a stream is being
  // replaced lands on the one that was running, which is harmless.
  if (stream) {
    stream->set_leave_hold(down, duration);
  }
}

void SessionManager::menu(const std::string &device, std::string item) {
  // Off the caller's thread: this comes from the control channel's single ENet
  // thread, and the runner's menu work can sit behind a launch or a screen
  // update for its whole timeout. The thread only holds the runner reference and
  // its own copies, never this manager, so a stop that races it is harmless.
  RunnerClient &runner = runner_;
  std::thread([&runner, device, item = std::move(item)] {
    try {
      runner.menu(device, item);
    } catch (const std::exception &error) {
      // The device keeps its stream; a menu that did not reach the runner is a
      // failed tap, not a failed session.
      logs::log(logs::warning, "[session {}] the runner did not get the menu: {}", device, error.what());
    }
  }).detach();
}

void SessionManager::poll_sources_once() {
  struct Running {
    std::string device;
    std::filesystem::path own_screen;
    std::shared_ptr<Stream> stream;
  };

  std::vector<Running> running;
  {
    std::lock_guard lock(mutex_);
    for (const auto &[device, launch] : launches_) {
      if (launch->stream && !launch->stream->failed()) {
        running.push_back({device, launch->screen.pipewire_socket, launch->stream});
      }
    }
  }

  for (const auto &entry : running) {
    bool was_failing = false;
    {
      std::lock_guard lock(mutex_);
      const auto it = launches_.find(entry.device);
      if (it == launches_.end() || it->second->stream != entry.stream) {
        continue; // cancelled, disconnected or relaunched since the list was made
      }
      was_failing = it->second->source_failed;
    }

    std::optional<std::string> failure;
    // The screen the device watches after this pass, for the input daemon (ADR
    // 0028): a join moves it, and the channel's datagrams follow.
    std::filesystem::path shown;
    try {
      // No answer for the device means the runner does not know its screen (it
      // restarted): the device sees its own screen, the one it launched on.
      const auto info = runner_.source(entry.device);
      shown = info ? info->pipewire_socket : entry.own_screen;
      // The TV's screen id is exactly "tv" and a device names its own screen after
      // itself: anything else is another screen the device joined. That is what
      // makes the stream mark its picture with the join pill (marker.hpp, ADR
      // 0033): the guest needs to know whose picture it sees.
      const bool on_tv = info && info->screen == "tv";
      const bool joined = info && info->screen != entry.device;
      if (entry.stream->switch_source(shown, joined, on_tv, info && info->app_front)) {
        logs::log(logs::info, "[session {}] the stream now shows screen {}", entry.device,
                  info ? info->screen : entry.device);
      }
    } catch (const std::exception &error) {
      // Never fatal: the stream keeps showing the screen it has.
      failure = error.what();
    }

    {
      std::lock_guard lock(mutex_);
      const auto it = launches_.find(entry.device);
      if (it != launches_.end()) {
        it->second->source_failed = failure.has_value();
        // Only after a pass that reached the runner: a stream that failed to
        // switch still shows its old screen, so input must stay on it too.
        if (!shown.empty() && !failure) {
          it->second->screen_socket = shown;
        }
      }
    }
    // One line per failing streak: this runs every second.
    if (failure && !was_failing) {
      logs::log(logs::warning, "[session {}] asking the runner for the stream's screen failed: {}",
                entry.device, *failure);
    } else if (!failure && was_failing) {
      logs::log(logs::info, "[session {}] the runner answers the stream's screen again", entry.device);
    }
  }
}

} // namespace couchdogs
