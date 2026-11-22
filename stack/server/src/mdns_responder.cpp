// Couchdogs' mDNS responder (see mdns_responder.hpp and ADR 0041). The wire
// format is mjansson/mdns's mdns.h, unmodified; what to answer is ours.

#include <mdns_responder.hpp>

#include <algorithm>
#include <cctype>
#include <chrono>
#include <cstring>
#include <memory>

#include <arpa/inet.h>
#include <ifaddrs.h>
#include <net/if.h>
#include <poll.h>
#include <sys/socket.h>
#include <unistd.h>

#include <mdns.h>

#include <helpers/logger.hpp>

namespace couchdogs::mdns {

namespace {

constexpr const char *kService = "_nvstream._tcp.local.";
constexpr const char *kDnsSdMeta = "_services._dns-sd._udp.local.";
constexpr std::uint16_t kMdnsPort = 5353;

std::string lower(std::string text) {
  std::transform(text.begin(), text.end(), text.begin(),
                 [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
  return text;
}

std::string normalised(const std::string &name) {
  std::string out = lower(name);
  if (out.empty() || out.back() != '.')
    out += '.';
  return out;
}

bool is_type(std::uint16_t qtype, std::uint16_t wanted) {
  return qtype == wanted || qtype == MDNS_RECORDTYPE_ANY;
}

bool same_lan(const LanAddress &a, const LanAddress &b) {
  if (a.v4.s_addr != b.v4.s_addr || a.v6.has_value() != b.v6.has_value())
    return false;
  return !a.v6 || std::memcmp(&*a.v6, &*b.v6, sizeof(in6_addr)) == 0;
}

/// A routable IPv6 address: devices that try AAAA first must not get a link-local
/// one, which needs an interface name they cannot know.
bool routable_v6(const in6_addr &addr) {
  return !IN6_IS_ADDR_LINKLOCAL(&addr) && !IN6_IS_ADDR_LOOPBACK(&addr) && !IN6_IS_ADDR_MULTICAST(&addr) &&
         !IN6_IS_ADDR_UNSPECIFIED(&addr) && !IN6_IS_ADDR_V4MAPPED(&addr);
}

/// The socket mdns.h's mdns_socket_open_ipv4 would make, except that a failed
/// group join on loopback is not fatal: the tests talk to the responder over
/// 127.0.0.1, where a container's lo may have no multicast.
int open_socket(const in_addr &interface, std::uint16_t port) {
  int sock = ::socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
  if (sock < 0)
    return -1;
  int one = 1;
  unsigned char ttl = 255; // RFC 6762 11: mDNS packets go out with TTL 255
  ::setsockopt(sock, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));
  ::setsockopt(sock, SOL_SOCKET, SO_REUSEPORT, &one, sizeof(one));
  ::setsockopt(sock, IPPROTO_IP, IP_MULTICAST_TTL, &ttl, sizeof(ttl));
  ::setsockopt(sock, IPPROTO_IP, IP_MULTICAST_IF, &interface, sizeof(interface));

  ip_mreq req{};
  req.imr_multiaddr.s_addr = htonl((224U << 24U) | 251U);
  req.imr_interface = interface;
  bool loopback = (ntohl(interface.s_addr) >> 24U) == 127U;
  if (::setsockopt(sock, IPPROTO_IP, IP_ADD_MEMBERSHIP, &req, sizeof(req)) != 0 && !loopback) {
    ::close(sock);
    return -1;
  }

  sockaddr_in addr{};
  addr.sin_family = AF_INET;
  addr.sin_addr.s_addr = INADDR_ANY;
  addr.sin_port = htons(port);
  if (::bind(sock, reinterpret_cast<sockaddr *>(&addr), sizeof(addr)) != 0) {
    ::close(sock);
    return -1;
  }
  return sock;
}

/// Everything one reply needs; the records point into `names`.
struct Context {
  const Names *names;
  LanAddress lan;
  std::uint16_t service_port;
  std::string meta = kDnsSdMeta;
  // mdns.h writes replies into this; it must be 32-bit aligned.
  alignas(4) char send_buffer[2048];

  mdns_string_t str(const std::string &s) const { return {s.c_str(), s.size()}; }

  mdns_record_t record(Record kind) const {
    mdns_record_t r{};
    switch (kind) {
    case Record::DnsSdPtr:
      r.name = str(meta);
      r.type = MDNS_RECORDTYPE_PTR;
      r.data.ptr.name = str(names->service);
      break;
    case Record::Ptr:
      r.name = str(names->service);
      r.type = MDNS_RECORDTYPE_PTR;
      r.data.ptr.name = str(names->instance);
      break;
    case Record::Srv:
      r.name = str(names->instance);
      r.type = MDNS_RECORDTYPE_SRV;
      r.data.srv.priority = 0;
      r.data.srv.weight = 0;
      r.data.srv.port = service_port;
      r.data.srv.name = str(names->host);
      break;
    case Record::Txt:
      // A valid TXT record (RFC 6763 6.1): Moonlight reads none of it, but some
      // resolvers drop a service whose TXT does not parse.
      r.name = str(names->instance);
      r.type = MDNS_RECORDTYPE_TXT;
      r.data.txt.key = {"couchdogs", 9};
      r.data.txt.value = {"1", 1};
      break;
    case Record::A:
      r.name = str(names->host);
      r.type = MDNS_RECORDTYPE_A;
      r.data.a.addr.sin_family = AF_INET;
      r.data.a.addr.sin_addr = lan.v4;
      break;
    case Record::Aaaa:
      r.name = str(names->host);
      r.type = MDNS_RECORDTYPE_AAAA;
      r.data.aaaa.addr.sin6_family = AF_INET6;
      if (lan.v6)
        r.data.aaaa.addr.sin6_addr = *lan.v6;
      break;
    }
    return r;
  }

  /// Everything the server owns, for announcements and goodbyes.
  void all_records(mdns_record_t &answer, std::vector<mdns_record_t> &additional) const {
    answer = record(Record::Ptr);
    additional = {record(Record::Srv), record(Record::Txt), record(Record::A)};
    if (lan.v6)
      additional.push_back(record(Record::Aaaa));
  }
};

/// mdns.h writes TXT records only while coalescing the authority and additional
/// sections, so a TXT given as the answer record is dropped while the header
/// still counts it (a569c47; the reply then fails to parse). A TXT answer is
/// put together here from mdns.h's own pieces, with the same class and TTL its
/// reply functions use.
void send_txt_answer(int sock, const sockaddr *from, size_t addrlen, bool unicast, uint16_t query_id,
                     uint16_t rtype, mdns_string_t qname, mdns_record_t txt,
                     std::vector<mdns_record_t> additional, char *buffer, size_t capacity) {
  auto *header = reinterpret_cast<mdns_header_t *>(buffer);
  header->query_id = htons(unicast ? query_id : 0);
  header->flags = htons(0x8400);
  header->questions = htons(unicast ? 1 : 0);
  header->answer_rrs = htons(1);
  header->authority_rrs = 0;
  header->additional_rrs = htons(mdns_answer_get_record_count(additional.data(), additional.size()));

  // Legacy unicast replies must not carry the cache-flush bit (RFC 6762 6.7).
  const uint16_t rclass = unicast ? MDNS_CLASS_IN : MDNS_CLASS_IN | MDNS_CACHE_FLUSH;
  const uint32_t ttl = unicast ? 10 : 60;
  txt.rclass = rclass;
  for (auto &record : additional)
    record.rclass = rclass;

  mdns_string_table_t strings = {{0}, 0, 0};
  void *data = buffer + sizeof(mdns_header_t);
  if (unicast)
    data = mdns_answer_add_question_unicast(buffer, capacity, data, static_cast<mdns_record_type_t>(rtype),
                                            qname.str, qname.length, &strings);
  if (data)
    data = mdns_answer_add_txt_record(buffer, capacity, data, &txt, 1, rclass, ttl, &strings);
  for (size_t i = 0; data && i < additional.size(); ++i) {
    mdns_record_t record = additional[i];
    mdns_record_update_rclass_ttl(&record, rclass, ttl);
    data = mdns_answer_add_record(buffer, capacity, data, record, &strings);
  }
  if (data)
    data = mdns_answer_add_txt_record(buffer, capacity, data, additional.data(), additional.size(), rclass, ttl,
                                      &strings);
  if (!data)
    return;
  const size_t size = static_cast<size_t>(static_cast<char *>(data) - buffer);
  if (unicast)
    mdns_unicast_send(sock, from, addrlen, buffer, size);
  else
    mdns_multicast_send(sock, buffer, size);
}

int on_packet(int sock, const sockaddr *from, size_t addrlen, mdns_entry_type_t entry, uint16_t query_id,
              uint16_t rtype, uint16_t rclass, uint32_t, const void *data, size_t size, size_t name_offset,
              size_t, size_t, size_t, void *user_data) {
  if (entry != MDNS_ENTRYTYPE_QUESTION)
    return 0;
  auto *ctx = static_cast<Context *>(user_data);

  char name_buffer[256];
  size_t offset = name_offset;
  mdns_string_t qname = mdns_string_extract(data, size, &offset, name_buffer, sizeof(name_buffer));
  std::string name(qname.str, qname.length);

  Selection sel = select(*ctx->names, name, rtype, true, ctx->lan.v6.has_value());
  if (sel.answers.empty())
    return 0;

  std::uint16_t source_port = 0;
  if (from->sa_family == AF_INET)
    source_port = ntohs(reinterpret_cast<const sockaddr_in *>(from)->sin_port);
  else if (from->sa_family == AF_INET6)
    source_port = ntohs(reinterpret_cast<const sockaddr_in6 *>(from)->sin6_port);
  bool unicast = reply_unicast(rclass, source_port);

  // mdns.h sends one answer record per reply; the other answers ride along as
  // additional records, which every resolver caches the same way.
  mdns_record_t answer = ctx->record(sel.answers.front());
  std::vector<mdns_record_t> additional;
  for (size_t i = 1; i < sel.answers.size(); ++i)
    additional.push_back(ctx->record(sel.answers[i]));
  for (Record kind : sel.additional)
    additional.push_back(ctx->record(kind));

  if (answer.type == MDNS_RECORDTYPE_TXT) {
    send_txt_answer(sock, from, addrlen, unicast, query_id, rtype, qname, answer, additional, ctx->send_buffer,
                    sizeof(ctx->send_buffer));
  } else if (unicast) {
    mdns_query_answer_unicast(sock, from, addrlen, ctx->send_buffer, sizeof(ctx->send_buffer), query_id,
                              static_cast<mdns_record_type_t>(rtype), qname.str, qname.length, answer, nullptr,
                              0, additional.data(), additional.size());
  } else {
    // Our SRV, TXT and address records are ours alone: the cache-flush bit tells
    // devices to drop what an old announcement said (mdns.h strips it from PTR).
    answer.rclass = MDNS_CLASS_IN | MDNS_CACHE_FLUSH;
    for (auto &r : additional)
      r.rclass = MDNS_CLASS_IN | MDNS_CACHE_FLUSH;
    mdns_query_answer_multicast(sock, ctx->send_buffer, sizeof(ctx->send_buffer), answer, nullptr, 0,
                                additional.data(), additional.size());
  }
  return 0;
}

} // namespace

std::string host_label(const std::string &hostname) {
  std::string label;
  for (unsigned char c : hostname) {
    if (label.size() == 63)
      break;
    label += std::isalnum(c) ? static_cast<char>(c) : '-';
  }
  if (label.find_first_not_of('-') == std::string::npos)
    return "Couchdogs";
  return label;
}

Names names_for(const std::string &hostname) {
  Names names;
  names.label = host_label(hostname);
  names.service = kService;
  names.instance = names.label + "." + kService;
  names.host = names.label + ".local.";
  return names;
}

Selection select(const Names &names, const std::string &qname, std::uint16_t qtype, bool have_v4,
                 bool have_v6) {
  Selection sel;
  const std::string name = normalised(qname);
  const auto add_addresses = [&](std::vector<Record> &into) {
    if (have_v4)
      into.push_back(Record::A);
    if (have_v6)
      into.push_back(Record::Aaaa);
  };

  if (name == kDnsSdMeta) {
    if (is_type(qtype, MDNS_RECORDTYPE_PTR))
      sel.answers = {Record::DnsSdPtr};
  } else if (name == normalised(names.service)) {
    if (is_type(qtype, MDNS_RECORDTYPE_PTR)) {
      sel.answers = {Record::Ptr};
      sel.additional = {Record::Srv, Record::Txt};
      add_addresses(sel.additional);
    }
  } else if (name == normalised(names.instance)) {
    if (qtype == MDNS_RECORDTYPE_ANY) {
      sel.answers = {Record::Srv, Record::Txt};
      add_addresses(sel.additional);
    } else if (qtype == MDNS_RECORDTYPE_SRV) {
      sel.answers = {Record::Srv};
      add_addresses(sel.additional);
      sel.additional.push_back(Record::Txt);
    } else if (qtype == MDNS_RECORDTYPE_TXT) {
      sel.answers = {Record::Txt};
    }
  } else if (name == normalised(names.host)) {
    if (qtype == MDNS_RECORDTYPE_ANY) {
      add_addresses(sel.answers);
    } else if (qtype == MDNS_RECORDTYPE_A && have_v4) {
      sel.answers = {Record::A};
      if (have_v6)
        sel.additional = {Record::Aaaa};
    } else if (qtype == MDNS_RECORDTYPE_AAAA && have_v6) {
      sel.answers = {Record::Aaaa};
      if (have_v4)
        sel.additional = {Record::A};
    }
  }
  return sel;
}

bool reply_unicast(std::uint16_t qclass, std::uint16_t source_port) {
  return (qclass & MDNS_UNICAST_RESPONSE) != 0 || source_port != kMdnsPort;
}

std::optional<LanAddress> detect_lan() {
  // The source address the kernel picks for the default route: no packet is
  // sent, connect() on UDP only chooses the route.
  int probe = ::socket(AF_INET, SOCK_DGRAM, 0);
  if (probe < 0)
    return std::nullopt;
  sockaddr_in target{};
  target.sin_family = AF_INET;
  target.sin_port = htons(53);
  ::inet_pton(AF_INET, "1.1.1.1", &target.sin_addr);
  sockaddr_in local{};
  socklen_t local_len = sizeof(local);
  bool ok = ::connect(probe, reinterpret_cast<sockaddr *>(&target), sizeof(target)) == 0 &&
            ::getsockname(probe, reinterpret_cast<sockaddr *>(&local), &local_len) == 0 &&
            local.sin_addr.s_addr != INADDR_ANY;
  ::close(probe);
  if (!ok)
    return std::nullopt;

  LanAddress lan;
  lan.v4 = local.sin_addr;

  ifaddrs *list = nullptr;
  if (::getifaddrs(&list) != 0)
    return lan;
  std::string interface;
  for (ifaddrs *it = list; it; it = it->ifa_next) {
    if (it->ifa_addr && it->ifa_addr->sa_family == AF_INET &&
        reinterpret_cast<sockaddr_in *>(it->ifa_addr)->sin_addr.s_addr == lan.v4.s_addr) {
      interface = it->ifa_name;
      break;
    }
  }
  for (ifaddrs *it = list; it && !interface.empty(); it = it->ifa_next) {
    if (it->ifa_addr && it->ifa_addr->sa_family == AF_INET6 && interface == it->ifa_name) {
      const in6_addr &addr = reinterpret_cast<sockaddr_in6 *>(it->ifa_addr)->sin6_addr;
      if (routable_v6(addr)) {
        lan.v6 = addr;
        break;
      }
    }
  }
  ::freeifaddrs(list);
  return lan;
}

Responder::Responder(std::string hostname, std::uint16_t service_port, std::uint16_t bind_port,
                     std::optional<LanAddress> fixed)
    : names_(names_for(hostname)), service_port_(service_port), bind_port_(bind_port), fixed_(fixed) {}

Responder::~Responder() { stop(); }

void Responder::start() { thread_ = std::thread([this] { run(); }); }

void Responder::stop() {
  stopping_ = true;
  if (thread_.joinable())
    thread_.join();
}

void Responder::run() {
  using clock = std::chrono::steady_clock;
  const auto sleep_unless_stopping = [this](std::chrono::seconds total) {
    for (auto waited = std::chrono::seconds(0); waited < total && !stopping_; waited += std::chrono::seconds(1))
      std::this_thread::sleep_for(std::chrono::seconds(1));
  };

  auto ctx = std::make_unique<Context>();
  ctx->names = &names_;
  ctx->service_port = service_port_;
  alignas(4) static thread_local char receive_buffer[4096];
  bool warned = false;
  bool announced_once = false;

  while (!stopping_) {
    std::optional<LanAddress> lan = fixed_ ? fixed_ : detect_lan();
    int sock = lan ? open_socket(lan->v4, bind_port_) : -1;
    if (sock < 0) {
      if (!warned)
        logs::log(logs::warning, "[mdns] no LAN announcement ({}): devices must add the host by address",
                  lan ? "cannot open the mDNS socket" : "no LAN address");
      warned = true;
      sleep_unless_stopping(std::chrono::seconds(5));
      continue;
    }
    warned = false;
    sockaddr_in bound{};
    socklen_t bound_len = sizeof(bound);
    if (::getsockname(sock, reinterpret_cast<sockaddr *>(&bound), &bound_len) == 0)
      bound_port_ = ntohs(bound.sin_port);
    sock_ = sock;
    ctx->lan = *lan;

    mdns_record_t answer;
    std::vector<mdns_record_t> additional;
    ctx->all_records(answer, additional);
    logs::log(logs::info, announced_once ? "[mdns] LAN address changed, announcing {} again"
                                         : "[mdns] announcing {} on the LAN",
              names_.label);
    announced_once = true;

    // RFC 6762 8.3: announce twice, one second apart.
    int announcements_left = 2;
    auto next_announce = clock::now();
    auto next_check = clock::now() + std::chrono::seconds(60);
    bool moved = false;
    while (!stopping_ && !moved) {
      if (announcements_left > 0 && clock::now() >= next_announce) {
        mdns_announce_multicast(sock, ctx->send_buffer, sizeof(ctx->send_buffer), answer, nullptr, 0,
                                additional.data(), additional.size());
        --announcements_left;
        next_announce = clock::now() + std::chrono::seconds(1);
      }
      pollfd pfd{sock, POLLIN, 0};
      if (::poll(&pfd, 1, 1000) > 0 && (pfd.revents & POLLIN))
        mdns_socket_listen(sock, receive_buffer, sizeof(receive_buffer), on_packet, ctx.get());
      if (!fixed_ && clock::now() >= next_check) {
        next_check = clock::now() + std::chrono::seconds(60);
        auto now = detect_lan();
        moved = now && !same_lan(*now, *lan);
      }
    }

    mdns_goodbye_multicast(sock, ctx->send_buffer, sizeof(ctx->send_buffer), answer, nullptr, 0,
                           additional.data(), additional.size());
    sock_ = -1;
    ::close(sock);
  }
}

} // namespace couchdogs::mdns
