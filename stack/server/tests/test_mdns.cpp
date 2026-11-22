// Couchdogs' mDNS responder (ADR 0041): which records answer which question, and
// one real exchange over loopback in the shape a one-shot resolver uses.
//
// Ours, not copied: mdns_cpp, which Wolf used, had no tests; mdns.h's own test
// program only browses.

#include <catch2/catch_test_macros.hpp>

#include <arpa/inet.h>
#include <chrono>
#include <cstdint>
#include <cstring>
#include <mdns_responder.hpp>
#include <optional>
#include <poll.h>
#include <string>
#include <sys/socket.h>
#include <thread>
#include <unistd.h>
#include <vector>

using namespace std::chrono_literals;
using couchdogs::mdns::Record;

namespace {

constexpr std::uint16_t kA = 1, kPtr = 12, kTxt = 16, kAaaa = 28, kSrv = 33, kAny = 255;

const couchdogs::mdns::Names kNames = couchdogs::mdns::names_for("Couchdogs");

std::vector<Record> answers(const std::string &name, std::uint16_t type, bool v6 = true) {
  return couchdogs::mdns::select(kNames, name, type, true, v6).answers;
}

std::vector<Record> additional(const std::string &name, std::uint16_t type, bool v6 = true) {
  return couchdogs::mdns::select(kNames, name, type, true, v6).additional;
}

std::vector<std::uint8_t> question(const std::string &name, std::uint16_t type) {
  std::vector<std::uint8_t> out = {0x12, 0x34, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0};
  size_t start = 0;
  while (start < name.size()) {
    size_t dot = name.find('.', start);
    if (dot == std::string::npos)
      dot = name.size();
    out.push_back(static_cast<std::uint8_t>(dot - start));
    out.insert(out.end(), name.begin() + static_cast<long>(start), name.begin() + static_cast<long>(dot));
    start = dot + 1;
  }
  out.insert(out.end(), {0, static_cast<std::uint8_t>(type >> 8), static_cast<std::uint8_t>(type), 0, 1});
  return out;
}

size_t skip_name(const std::vector<std::uint8_t> &p, size_t o) {
  while (o < p.size()) {
    if ((p[o] & 0xC0) == 0xC0)
      return o + 2;
    if (p[o] == 0)
      return o + 1;
    o += 1 + p[o];
  }
  return o;
}

std::uint16_t u16(const std::vector<std::uint8_t> &p, size_t o) {
  return static_cast<std::uint16_t>((p[o] << 8) | p[o + 1]);
}

struct Rr {
  std::uint16_t type;
  std::vector<std::uint8_t> data;
};

struct Reply {
  std::uint16_t id, flags;
  std::vector<Rr> records; // answers then additional
  size_t answer_count;
};

Reply parse(const std::vector<std::uint8_t> &p) {
  Reply r{u16(p, 0), u16(p, 2), {}, u16(p, 6)};
  size_t o = 12;
  for (int i = 0; i < u16(p, 4); ++i)
    o = skip_name(p, o) + 4;
  size_t total = u16(p, 6) + u16(p, 8) + u16(p, 10);
  for (size_t i = 0; i < total; ++i) {
    o = skip_name(p, o);
    std::uint16_t type = u16(p, o), length = u16(p, o + 8);
    o += 10;
    r.records.push_back({type, {p.begin() + static_cast<long>(o), p.begin() + static_cast<long>(o + length)}});
    o += length;
  }
  return r;
}

/// Sends one question from a random port, like a one-shot resolver, and returns
/// the reply, if one came within two seconds.
std::optional<Reply> ask(std::uint16_t port, const std::string &name, std::uint16_t type) {
  int sock = ::socket(AF_INET, SOCK_DGRAM, 0);
  sockaddr_in to{};
  to.sin_family = AF_INET;
  to.sin_port = htons(port);
  to.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
  auto packet = question(name, type);
  ::sendto(sock, packet.data(), packet.size(), 0, reinterpret_cast<sockaddr *>(&to), sizeof(to));
  pollfd pfd{sock, POLLIN, 0};
  std::optional<Reply> reply;
  if (::poll(&pfd, 1, 2000) > 0) {
    std::vector<std::uint8_t> buffer(4096);
    ssize_t got = ::recv(sock, buffer.data(), buffer.size(), 0);
    if (got > 12) {
      buffer.resize(static_cast<size_t>(got));
      reply = parse(buffer);
    }
  }
  ::close(sock);
  return reply;
}

} // namespace

TEST_CASE("the service PTR answers with everything needed to connect") {
  CHECK(answers("_nvstream._tcp.local.", kPtr) == std::vector{Record::Ptr});
  CHECK(additional("_nvstream._tcp.local.", kPtr) ==
        std::vector{Record::Srv, Record::Txt, Record::A, Record::Aaaa});
  CHECK(additional("_nvstream._tcp.local.", kPtr, false) == std::vector{Record::Srv, Record::Txt, Record::A});
}

TEST_CASE("Android's separate SRV, TXT and A questions are answered") {
  CHECK(answers("Couchdogs._nvstream._tcp.local.", kSrv) == std::vector{Record::Srv});
  CHECK(additional("Couchdogs._nvstream._tcp.local.", kSrv) ==
        std::vector{Record::A, Record::Aaaa, Record::Txt});
  CHECK(answers("Couchdogs._nvstream._tcp.local.", kTxt) == std::vector{Record::Txt});
  CHECK(answers("Couchdogs.local.", kA) == std::vector{Record::A});
  CHECK(additional("Couchdogs.local.", kA) == std::vector{Record::Aaaa});
  CHECK(answers("Couchdogs.local.", kAaaa) == std::vector{Record::Aaaa});
  CHECK(answers("Couchdogs.local.", kAaaa, false).empty());
}

TEST_CASE("ANY questions get every record of the name") {
  CHECK(answers("Couchdogs._nvstream._tcp.local.", kAny) == std::vector{Record::Srv, Record::Txt});
  CHECK(answers("Couchdogs.local.", kAny) == std::vector{Record::A, Record::Aaaa});
  CHECK(answers("_nvstream._tcp.local.", kAny) == std::vector{Record::Ptr});
}

TEST_CASE("the DNS-SD meta query lists the service") {
  CHECK(answers("_services._dns-sd._udp.local.", kPtr) == std::vector{Record::DnsSdPtr});
}

TEST_CASE("names match in any case, with or without the last dot") {
  CHECK(answers("couchdogs.LOCAL", kA) == std::vector{Record::A});
  CHECK(answers("_NVSTREAM._tcp.local", kPtr) == std::vector{Record::Ptr});
}

TEST_CASE("other names and types get no reply") {
  CHECK(answers("_airplay._tcp.local.", kPtr).empty());
  CHECK(answers("Other.local.", kA).empty());
  CHECK(answers("Couchdogs._nvstream._tcp.local.", kA).empty());
  CHECK(answers("Couchdogs.local.", kSrv).empty());
}

TEST_CASE("host names become one DNS label") {
  CHECK(couchdogs::mdns::host_label("Couchdogs") == "Couchdogs");
  CHECK(couchdogs::mdns::host_label("Living room.TV") == "Living-room-TV");
  CHECK(couchdogs::mdns::host_label("") == "Couchdogs");
  CHECK(couchdogs::mdns::host_label("...") == "Couchdogs");
  CHECK(couchdogs::mdns::host_label(std::string(80, 'a')).size() == 63);
  CHECK(kNames.instance == "Couchdogs._nvstream._tcp.local.");
  CHECK(kNames.host == "Couchdogs.local.");
}

TEST_CASE("replies go unicast for the QU bit or a one-shot asker") {
  CHECK(couchdogs::mdns::reply_unicast(0x8001, 5353));
  CHECK(couchdogs::mdns::reply_unicast(0x0001, 40000));
  CHECK_FALSE(couchdogs::mdns::reply_unicast(0x0001, 5353));
}

TEST_CASE("a one-shot query over loopback gets the address and the port") {
  couchdogs::mdns::LanAddress lan;
  lan.v4.s_addr = htonl(INADDR_LOOPBACK);
  couchdogs::mdns::Responder responder("Couchdogs", 47989, 0, lan);
  responder.start();
  for (int i = 0; i < 200 && responder.port() == 0; ++i)
    std::this_thread::sleep_for(10ms);
  REQUIRE(responder.port() != 0);

  auto a = ask(responder.port(), "Couchdogs.local", kA);
  REQUIRE(a);
  CHECK(a->id == 0x1234);
  CHECK((a->flags & 0x8000) != 0);
  REQUIRE(a->answer_count == 1);
  REQUIRE(a->records[0].type == kA);
  REQUIRE(a->records[0].data.size() == 4);
  CHECK(a->records[0].data == std::vector<std::uint8_t>{127, 0, 0, 1});

  auto srv = ask(responder.port(), "couchdogs._nvstream._tcp.local", kSrv);
  REQUIRE(srv);
  REQUIRE(srv->records.size() >= 2);
  REQUIRE(srv->records[0].type == kSrv);
  CHECK(u16(srv->records[0].data, 4) == 47989);
  CHECK(srv->records[1].type == kA);

  auto txt = ask(responder.port(), "Couchdogs._nvstream._tcp.local", kTxt);
  REQUIRE(txt);
  REQUIRE(txt->records[0].type == kTxt);
  // One length-prefixed string, RFC 6763 6.1.
  CHECK(txt->records[0].data == std::vector<std::uint8_t>{11, 'c', 'o', 'u', 'c', 'h', 'd', 'o', 'g', 's', '=', '1'});

  CHECK_FALSE(ask(responder.port(), "Other.local", kA));
  responder.stop();
}
