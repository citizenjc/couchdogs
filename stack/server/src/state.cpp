// Couchdogs' own server state (M6a Task 2). See state.hpp for what it holds.
//
// Files in the state directory, all plain text so an operator can read them
// without a tool: cert.pem, key.pem (0600), uniqueid, hostname, clients.json.

#include <state.hpp>

#include <algorithm>
#include <boost/json.hpp>
// Boost.JSON header-only: its definitions live in this one translation unit, so
// the server (and the tests) need no boost_json library.
#include <boost/json/src.hpp>
#include <boost/uuid/random_generator.hpp>
#include <boost/uuid/uuid_io.hpp>
#include <crypto/crypto.hpp>
#include <fcntl.h>
#include <fstream>
#include <iterator>
#include <openssl/x509.h>
#include <stdexcept>
#include <string_view>
#include <sys/stat.h>
#include <unistd.h>
#include <vector>

namespace couchdogs {
namespace {

// Shown in Moonlight as the host name when there is no imported Wolf hostname.
constexpr char kDefaultHostname[] = "Couchdogs";

std::string read_file(const std::filesystem::path &file) {
  if (!std::filesystem::exists(file)) {
    return {};
  }
  std::ifstream in(file, std::ios::binary);
  if (!in) {
    throw std::runtime_error("unable to read " + file.string());
  }
  return {std::istreambuf_iterator<char>(in), std::istreambuf_iterator<char>()};
}

/// File content without the line ending an editor or `import_wolf.py` may add.
std::string read_line_file(const std::filesystem::path &file) {
  auto content = read_file(file);
  while (!content.empty() && (content.back() == '\n' || content.back() == '\r')) {
    content.pop_back();
  }
  return content;
}

/// Writes with an explicit mode: the private key must never leak through the
/// process umask, and the id files stay readable to the operator.
void write_file(const std::filesystem::path &file, std::string_view content, mode_t mode) {
  int fd = ::open(file.c_str(), O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, mode);
  if (fd < 0) {
    throw std::runtime_error("unable to write " + file.string());
  }
  // O_CREAT's mode is filtered by the umask; set it again so 0600 is 0600.
  if (::fchmod(fd, mode) != 0) {
    ::close(fd);
    throw std::runtime_error("unable to set permissions on " + file.string());
  }

  const char *data = content.data();
  std::size_t left = content.size();
  while (left > 0) {
    auto written = ::write(fd, data, left);
    if (written < 0) {
      ::close(fd);
      throw std::runtime_error("unable to write " + file.string());
    }
    data += written;
    left -= static_cast<std::size_t>(written);
  }
  if (::close(fd) != 0) {
    throw std::runtime_error("unable to write " + file.string());
  }
}

std::vector<ClientCert> read_clients(const std::filesystem::path &file) {
  const auto content = read_file(file);
  if (content.empty()) {
    return {};
  }

  std::vector<ClientCert> clients;
  auto parsed = boost::json::parse(content);
  if (!parsed.is_array()) {
    throw std::runtime_error("clients.json is not an array");
  }
  for (const auto &item : parsed.as_array()) {
    if (!item.is_object()) {
      continue;
    }
    const auto &object = item.as_object();
    ClientCert client;
    if (const auto *name = object.if_contains("name"); name && name->is_string()) {
      client.name = name->as_string().c_str();
    }
    if (const auto *pem = object.if_contains("cert"); pem && pem->is_string()) {
      client.pem = pem->as_string().c_str();
    }
    if (!client.pem.empty()) { // an entry without a cert authorises nobody
      clients.push_back(std::move(client));
    }
  }
  return clients;
}

std::string serialize_clients(const std::vector<ClientCert> &clients) {
  boost::json::array array;
  for (const auto &client : clients) {
    boost::json::object object;
    object["name"] = client.name;
    object["cert"] = client.pem;
    array.push_back(std::move(object));
  }
  return boost::json::serialize(array);
}

} // namespace

State load_state(const std::filesystem::path &state_dir) {
  std::filesystem::create_directories(state_dir);

  State state;
  state.cert_pem = read_file(state_dir / "cert.pem");
  state.key_pem = read_file(state_dir / "key.pem");
  if (state.cert_pem.empty() || state.key_pem.empty()) {
    // A certificate without its key cannot serve TLS, so generate both instead
    // of keeping half an identity. Wolf's crypto helpers do the OpenSSL work.
    auto key = x509::generate_key();
    auto cert = x509::generate_x509(key);
    state.cert_pem = x509::get_cert_pem(cert);
    state.key_pem = x509::get_pkey_content(key);
    write_file(state_dir / "key.pem", state.key_pem, 0600);
    write_file(state_dir / "cert.pem", state.cert_pem, 0644);
  }

  // The private key may come from an older state dir or from Wolf's import
  // with looser permissions; tighten it on every start rather than trust it.
  if (!state.key_pem.empty() && ::chmod((state_dir / "key.pem").c_str(), 0600) != 0) {
    throw std::runtime_error("unable to set permissions on " + (state_dir / "key.pem").string());
  }

  state.uniqueid = read_line_file(state_dir / "uniqueid");
  if (state.uniqueid.empty()) {
    state.uniqueid = boost::uuids::to_string(boost::uuids::random_generator()());
    write_file(state_dir / "uniqueid", state.uniqueid, 0644);
  }

  state.hostname = read_line_file(state_dir / "hostname");
  if (state.hostname.empty()) {
    state.hostname = kDefaultHostname;
    write_file(state_dir / "hostname", state.hostname, 0644);
  }

  state.clients = read_clients(state_dir / "clients.json");
  return state;
}

void add_client(const std::filesystem::path &state_dir, const ClientCert &client) {
  std::filesystem::create_directories(state_dir);
  auto clients = read_clients(state_dir / "clients.json");

  // Pairing the same certificate twice replaces the entry, as Wolf's pair() does,
  // so a device that re-pairs does not appear twice.
  auto existing = std::find_if(clients.begin(), clients.end(),
                               [&client](const ClientCert &other) { return other.pem == client.pem; });
  if (existing != clients.end()) {
    *existing = client;
  } else {
    clients.push_back(client);
  }

  // Temp file in the same directory, then rename: atomic on POSIX, and a reader
  // (the next load_state, after a crash) never sees a truncated list.
  const auto target = state_dir / "clients.json";
  const auto temporary = state_dir / ("clients.json." + std::to_string(::getpid()) + ".tmp");
  write_file(temporary, serialize_clients(clients), 0600);
  std::filesystem::rename(temporary, target);
}

std::string device_id(const std::string &client_pem) {
  auto cert = x509::cert_from_string(client_pem);
  if (!cert) {
    throw std::runtime_error("unable to parse the client certificate");
  }

  const int length = i2d_X509(cert.get(), nullptr);
  if (length <= 0) {
    throw std::runtime_error("unable to encode the client certificate");
  }
  std::string der(static_cast<std::size_t>(length), '\0');
  auto *cursor = reinterpret_cast<unsigned char *>(der.data());
  i2d_X509(cert.get(), &cursor);

  return "d" + crypto::sha256(der).substr(0, 12);
}

} // namespace couchdogs
