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
#include <cctype>
#include <cstdint>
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

/// ASCII lower case, for comparing picked names (ADR 0029): "Phone" and
/// "phone" are the same name to a person reading the TV.
std::string lower_name(std::string text) {
  for (auto &c : text) {
    c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
  }
  return text;
}

/// Whether a codepoint is one of Unicode's format characters (category Cf) that
/// a device name must not carry: a bidi override (U+202E) draws "Phone" as
/// "enohP" on the TV, and the invisible joiners make a name nobody can read.
/// The list is the Cf ranges names actually meet; a name is short and ASCII or
/// a DNS label, so this is the whole of what matters.
bool is_format_character(std::uint32_t code) {
  return code == 0x00AD || code == 0x061C || code == 0x180E ||
         (code >= 0x200B && code <= 0x200F) || // zero width space .. right-to-left mark
         (code >= 0x202A && code <= 0x202E) || // bidi embeddings and overrides
         (code >= 0x2060 && code <= 0x2064) || // word joiner, invisible operators
         (code >= 0x2066 && code <= 0x206F) || // bidi isolates, deprecated format characters
         code == 0xFEFF ||                     // zero width no-break space
         (code >= 0xFFF9 && code <= 0xFFFB) || // interlinear annotation
         (code >= 0x1D173 && code <= 0x1D17A); // musical format characters
}

/// The end of the last complete UTF-8 sequence at or under `limit`: a name cut
/// to kMaxDeviceName bytes is never stored half a character (clients.json could
/// not hold one, and a card would draw a box). A byte that is not UTF-8 ends it.
std::size_t utf8_length(const std::string &text, std::size_t limit) {
  std::size_t i = 0;
  while (i < text.size() && i < limit) {
    const auto lead = static_cast<unsigned char>(text[i]);
    std::size_t length = 1;
    if ((lead & 0xE0) == 0xC0) {
      length = 2;
    } else if ((lead & 0xF0) == 0xE0) {
      length = 3;
    } else if ((lead & 0xF8) == 0xF0) {
      length = 4;
    } else if ((lead & 0x80) != 0) {
      return i; // a continuation byte with no lead, or a stray 0xF8..: stop before it
    }
    if (i + length > limit || i + length > text.size()) {
      return i;
    }
    i += length;
  }
  return i;
}

/// The name cut to at most `limit` bytes, without a trailing space the cut may
/// have left ("Phone " reads as a mistake on a card).
std::string cut_name(const std::string &name, std::size_t limit) {
  std::string cut = name.substr(0, utf8_length(name, limit));
  while (!cut.empty() && cut.back() == ' ') {
    cut.pop_back();
  }
  return cut;
}

} // namespace

std::string clean_device_name(const std::string &raw) {
  // Decoded sequence by sequence: a control or a format character is dropped as
  // a whole, half a character is never stored (clients.json holds UTF-8 only),
  // and a byte that is not UTF-8 at all is dropped rather than saved.
  std::string name;
  name.reserve(raw.size());
  for (std::size_t i = 0; i < raw.size();) {
    const auto byte = static_cast<unsigned char>(raw[i]);
    if (byte < 0x20 || byte == 0x7f) {
      ++i; // C0 controls and DEL
      continue;
    }
    if (byte < 0x80) {
      name.push_back(raw[i]);
      ++i;
      continue;
    }
    std::size_t length = 0;
    std::uint32_t code = 0;
    if ((byte & 0xE0) == 0xC0) {
      length = 2;
      code = byte & 0x1F;
    } else if ((byte & 0xF0) == 0xE0) {
      length = 3;
      code = byte & 0x0F;
    } else if ((byte & 0xF8) == 0xF0) {
      length = 4;
      code = byte & 0x07;
    }
    bool valid = length != 0 && i + length <= raw.size();
    for (std::size_t k = 1; valid && k < length; ++k) {
      const auto next = static_cast<unsigned char>(raw[i + k]);
      if ((next & 0xC0) != 0x80) {
        valid = false;
        break;
      }
      code = (code << 6) | (next & 0x3F);
    }
    if (!valid) {
      ++i; // not UTF-8: the byte goes, the name still works
      continue;
    }
    // Well formed is not enough: an overlong form hides a control character
    // behind two bytes (C0 80 is U+0000, C1 BF is U+007F), a surrogate is half
    // of a pair (ED A0 80 is U+D800), and past U+10FFFF there is no character.
    // clients.json is parsed by boost::json, which refuses all three, so one
    // such byte would break every later start. The bytes go one at a time, as
    // for any other invalid input; the rest of the sequence follows as stray
    // continuation bytes.
    const std::uint32_t shortest = length == 2 ? 0x80 : length == 3 ? 0x800 : 0x10000;
    if (code < shortest || code > 0x10FFFF || (code >= 0xD800 && code <= 0xDFFF)) {
      ++i;
      continue;
    }
    // C1 controls (U+0080..U+009F) are control characters as much as C0 is,
    // and a format character is invisible or reorders what follows it.
    const bool control = code >= 0x80 && code <= 0x9F;
    if (!control && !is_format_character(code)) {
      name.append(raw, i, length);
    }
    i += length;
  }
  const auto first = name.find_first_not_of(' ');
  if (first == std::string::npos) {
    return {}; // only spaces and controls: the caller refuses it
  }
  name = name.substr(first, name.find_last_not_of(' ') - first + 1);
  return cut_name(name, kMaxDeviceName);
}

bool touch_device_name(const std::string &name) {
  // The kind is the name, as the PIN card stores it: "Phone", or "Phone 2" when
  // one is taken (unique_device_name's number after one space).
  std::string_view rest = name;
  while (!rest.empty() && std::isspace(static_cast<unsigned char>(rest.front()))) {
    rest.remove_prefix(1);
  }
  while (!rest.empty() && std::isspace(static_cast<unsigned char>(rest.back()))) {
    rest.remove_suffix(1);
  }
  if (const auto space = rest.rfind(' '); space != std::string_view::npos) {
    const auto number = rest.substr(space + 1);
    if (number.empty() || !std::all_of(number.begin(), number.end(),
                                       [](unsigned char c) { return std::isdigit(c) != 0; })) {
      return false;
    }
    rest = rest.substr(0, space);
  }
  std::string kind(rest);
  std::transform(kind.begin(), kind.end(), kind.begin(),
                 [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
  return kind == "handheld" || kind == "phone" || kind == "tablet";
}

std::string unique_device_name(const std::vector<ClientCert> &clients, const std::string &wanted,
                               const std::string &except_pem) {
  const auto taken = [&clients, &except_pem](const std::string &name) {
    const auto lowered = lower_name(name);
    return std::any_of(clients.begin(), clients.end(), [&lowered, &except_pem](const ClientCert &other) {
      // A device keeping its own name (re-pairing, or renamed to what it is
      // called now) does not clash with itself.
      return (except_pem.empty() || other.pem != except_pem) && lower_name(other.name) == lowered;
    });
  };

  if (wanted.empty() || !taken(wanted)) {
    return wanted;
  }
  for (int number = 2; number < 1000; ++number) {
    const auto suffix = " " + std::to_string(number);
    const auto base = cut_name(wanted, kMaxDeviceName - suffix.size());
    auto candidate = base + suffix;
    if (!taken(candidate)) {
      return candidate;
    }
  }
  return wanted; // a thousand devices under one name: a duplicate beats a refusal
}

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

  save_clients(state_dir, clients);
}

void save_clients(const std::filesystem::path &state_dir, const std::vector<ClientCert> &clients) {
  std::filesystem::create_directories(state_dir);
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
