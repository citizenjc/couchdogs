// Couchdogs' mDNS responder: announces the server as `_nvstream._tcp` so every
// Moonlight on the LAN lists it without the address being typed in.
//
// Ours, on top of mjansson/mdns's `mdns.h` (Unlicense, pinned in CMakeLists.txt,
// used unmodified; ADR 0041). Wolf's mdns_cpp answered only the PTR question, but
// Moonlight resolves a service through separate SRV, TXT and A questions
// (qmdnsengine on desktop, NsdManager on Android), so it never got the address. This answers
// every question a DNS-SD resolver asks, unicast or multicast as asked.

#pragma once

#include <atomic>
#include <cstdint>
#include <optional>
#include <string>
#include <thread>
#include <vector>

#include <netinet/in.h>

namespace couchdogs::mdns {

/// The records the responder can send.
enum class Record { DnsSdPtr, Ptr, Srv, Txt, A, Aaaa };

/// The names the server answers for, with a trailing dot. The label keeps its
/// case (devices show it); questions are matched case-insensitively.
struct Names {
  std::string label;    ///< the host name as one DNS label, e.g. "Couchdogs"
  std::string service;  ///< "_nvstream._tcp.local."
  std::string instance; ///< "<label>._nvstream._tcp.local."
  std::string host;     ///< "<label>.local."
};

/// The host name as a DNS label: letters, digits and '-', anything else '-',
/// "Couchdogs" when nothing is left, at most 63 characters.
std::string host_label(const std::string &hostname);

Names names_for(const std::string &hostname);

/// What to send for one question: the answer records and the additional ones.
/// Empty answers mean no reply (not our name, or a type we do not have).
struct Selection {
  std::vector<Record> answers;
  std::vector<Record> additional;
};

/// `qname` as written in the question (any case, with or without the last dot),
/// `qtype` the DNS type number (1 A, 12 PTR, 16 TXT, 28 AAAA, 33 SRV, 255 ANY).
Selection select(const Names &names, const std::string &qname, std::uint16_t qtype, bool have_v4,
                 bool have_v6);

/// Answer unicast to the asker when the question says so (QU bit) or when the
/// asker is not on port 5353 (a one-shot "legacy" query, RFC 6762 6.7).
bool reply_unicast(std::uint16_t qclass, std::uint16_t source_port);

/// The address devices should use: the source address of the default route,
/// plus a routable IPv6 address on the same interface when it has one.
struct LanAddress {
  in_addr v4{};
  std::optional<in6_addr> v6;
};

std::optional<LanAddress> detect_lan();

class Responder {
public:
  /// Answers on `bind_port` (5353 on the LAN). `fixed` skips detection, for tests:
  /// the socket then joins the group on that v4 address.
  Responder(std::string hostname, std::uint16_t service_port, std::uint16_t bind_port = 5353,
            std::optional<LanAddress> fixed = std::nullopt);
  ~Responder();

  Responder(const Responder &) = delete;
  Responder &operator=(const Responder &) = delete;

  void start();
  /// Sends a goodbye and joins the thread (it wakes at least once a second).
  void stop();

  /// The port the socket is bound to, once `start()` returned (for tests).
  std::uint16_t port() const { return bound_port_.load(); }

private:
  void run();

  Names names_;
  std::uint16_t service_port_;
  std::uint16_t bind_port_;
  std::optional<LanAddress> fixed_;
  std::atomic<bool> stopping_{false};
  std::atomic<std::uint16_t> bound_port_{0};
  std::atomic<int> sock_{-1};
  std::thread thread_;
};

} // namespace couchdogs::mdns
