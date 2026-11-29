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

/// The runner's `{"screen", "pipewire"}` answer.
ScreenInfo parse_screen(const std::string &body) {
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
  // Optional: a runner older than ADR 0048 answers without it, and a shell (no
  // app) answers null. Anything but a non-empty string is "no app".
  if (const auto *front = object.if_contains("front"); front && front->is_string()) {
    screen.app_front = !front->as_string().empty();
  }
  return screen;
}

} // namespace

HttpRunnerClient::HttpRunnerClient(std::string url,
                                   std::chrono::milliseconds timeout,
                                   std::chrono::milliseconds source_timeout)
    : url_(std::move(url)), timeout_(timeout), source_timeout_(source_timeout) {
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

ScreenInfo HttpRunnerClient::open_screen(const std::string &device, int width, int height, int fps,
                                         const std::string &name) {
  boost::json::object request;
  request["device"] = device;
  request["width"] = width;
  request["height"] = height;
  request["fps"] = fps;
  if (!name.empty()) {
    // The runner keeps only text from it (it is a client's own choice).
    request["name"] = name;
  }

  return parse_screen(post("/screens", boost::json::serialize(request), timeout_));
}

void HttpRunnerClient::release_screen(const std::string &device) {
  // The device id is `d` plus hex (device_id), so it needs no escaping in a path.
  (void)post("/screens/" + device + "/release", "{}", timeout_);
}

void HttpRunnerClient::menu(const std::string &device, const std::string &item) {
  // {} opens it; a named item carries it out or dismisses it. Opening only reads
  // what is in front, so the short timeout keeps a hung runner from parking the
  // detached menu thread; an item may stop an app (a docker stop inside the
  // request), which outlasts the short one, so it gets the normal timeout.
  boost::json::object request;
  if (!item.empty()) {
    request["item"] = item;
  }
  (void)post("/screens/" + device + "/menu", boost::json::serialize(request),
             item.empty() ? source_timeout_ : timeout_);
}

std::optional<ScreenInfo> HttpRunnerClient::source(const std::string &device) {
  const auto path = "/screens/" + device + "/source";
  const auto answer = request("GET", path, "", source_timeout_);
  // 404: the runner has no screen for the device (it restarted, or released it).
  // The stream then shows the device's own screen, which is what it opened.
  if (answer.status.starts_with("404")) {
    return std::nullopt;
  }
  if (!answer.status.starts_with("200")) {
    throw std::runtime_error(std::format("the runner answered {} for {}", answer.status, path));
  }
  return parse_screen(answer.body);
}

HttpRunnerClient::Answer HttpRunnerClient::request(const std::string &method,
                                                   const std::string &path,
                                                   const std::string &body,
                                                   std::chrono::milliseconds timeout) {
  std::shared_ptr<SimpleWeb::Client<SimpleWeb::HTTP>::Response> response;
  try {
    SimpleWeb::Client<SimpleWeb::HTTP> client(host_port_);
    client.config.timeout = timeout_seconds(timeout);
    client.config.timeout_connect = client.config.timeout;
    response = client.request(method, path, body, {{"Content-Type", "application/json"}, {"Accept", "application/json"}});
  } catch (const std::exception &error) {
    // A refused connection, a timeout or a protocol error: Simple-Web-Server
    // throws its own error type, which must not escape as one the RTSP and HTTP
    // layers do not know.
    throw std::runtime_error(std::format("the runner is unreachable for {}: {}", path, error.what()));
  }
  // Simple-Web-Server's status_code is the whole line ("200 OK"), not the number.
  return {response->status_code, response->content.string()};
}

std::string HttpRunnerClient::post(const std::string &path, const std::string &body,
                                   std::chrono::milliseconds timeout) {
  auto answer = request("POST", path, body, timeout);
  if (!answer.status.starts_with("200")) {
    // The status only: the runner's body is its own business and the log this
    // ends up in must not grow a copy of it.
    throw std::runtime_error(std::format("the runner answered {} for {}", answer.status, path));
  }
  return std::move(answer.body);
}

} // namespace couchdogs
