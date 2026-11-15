// Couchdogs' runner client (M6a Task 8). See runner_client.hpp for what it is.
//
// Ours, not copied: Wolf had no runner screen API, so there is no upstream file
// to credit. Simple-Web-Server's client is the fork Wolf pins for the server
// side.

#include <runner_client.hpp>

#include <format>
#include <stdexcept>
#include <string_view>

#include <boost/json.hpp>
#include <client_http.hpp>

namespace couchdogs {
namespace {

/// Rounds up, because Simple-Web-Server's client timeout is in whole seconds and
/// a timeout shorter than asked would cut a slow screen off early.
long timeout_seconds(std::chrono::milliseconds timeout) {
  return static_cast<long>((timeout.count() + 999) / 1000);
}

/// The JSON field `name` of `object` as a string, or a runtime_error naming what
/// the runner answered without.
std::string required_string(const boost::json::object &object, std::string_view name) {
  const auto *value = object.if_contains(name);
  if (!value || !value->is_string()) {
    throw std::runtime_error(std::format("the runner's screen answer has no \"{}\"", name));
  }
  return std::string(value->as_string());
}

} // namespace

HttpRunnerClient::HttpRunnerClient(std::string url, std::chrono::milliseconds timeout)
    : url_(std::move(url)), timeout_(timeout) {
  while (!url_.empty() && url_.back() == '/') {
    url_.pop_back();
  }
  // Simple-Web-Server's client takes `host:port`, not a URL. RUNNER_URL is a http
  // URL (there is no reason to talk TLS to the runner on the compose network).
  static constexpr std::string_view kScheme = "http://";
  if (url_.starts_with(kScheme)) {
    host_port_ = url_.substr(kScheme.size());
  } else {
    host_port_ = url_;
  }
  if (host_port_.empty()) {
    throw std::invalid_argument("the runner url is empty");
  }
}

ScreenInfo HttpRunnerClient::open_screen(const std::string &device, int width, int height, int fps) {
  boost::json::object request;
  request["device"] = device;
  request["width"] = width;
  request["height"] = height;
  request["fps"] = fps;

  const auto body = post("/screens", boost::json::serialize(request));

  boost::json::value parsed;
  try {
    parsed = boost::json::parse(body);
  } catch (const std::exception &) {
    throw std::runtime_error("the runner's screen answer is not JSON");
  }
  if (!parsed.is_object()) {
    throw std::runtime_error("the runner's screen answer is not a JSON object");
  }
  const auto &object = parsed.as_object();
  ScreenInfo screen;
  screen.screen = required_string(object, "screen");
  screen.pipewire_socket = required_string(object, "pipewire");
  return screen;
}

void HttpRunnerClient::release_screen(const std::string &device) {
  // The device id is `d` plus hex (device_id), so it needs no escaping in a path.
  (void)post("/screens/" + device + "/release", "{}");
}

std::string HttpRunnerClient::post(const std::string &path, const std::string &body) {
  std::shared_ptr<SimpleWeb::Client<SimpleWeb::HTTP>::Response> response;
  try {
    SimpleWeb::Client<SimpleWeb::HTTP> client(host_port_);
    client.config.timeout = timeout_seconds(timeout_);
    client.config.timeout_connect = client.config.timeout;
    response = client.request("POST", path, body, {{"Content-Type", "application/json"}, {"Accept", "application/json"}});
  } catch (const std::exception &error) {
    // A refused connection, a timeout or a protocol error: Simple-Web-Server
    // throws its own error type, which must not escape as one the RTSP and HTTP
    // layers do not know.
    throw std::runtime_error(std::format("the runner is unreachable for {}: {}", path, error.what()));
  }

  // Simple-Web-Server's status_code is the whole line ("200 OK"), not the number.
  if (!response->status_code.starts_with("200")) {
    // The status only: the runner's body is its own business and the log this
    // ends up in must not grow a copy of it.
    throw std::runtime_error(std::format("the runner answered {} for {}", response->status_code, path));
  }
  return response->content.string();
}

} // namespace couchdogs
