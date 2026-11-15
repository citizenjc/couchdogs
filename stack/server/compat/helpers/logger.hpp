// Ours, not copied: the one interface Wolf's protocol code expects from Wolf's
// own logger (src/core/src/platforms/all/helpers/helpers/logger.hpp).
//
// Wolf's `rtsp/parser.hpp` logs a parse error through `helpers/logger.hpp`,
// which drags in boost-log and fmt. That is a dependency the server does not
// need yet, so this header provides the same names (`logs::warning`,
// `logs::log`) on std::format, and nothing else. Replace it with our own
// logger when the server grows one.
#pragma once

#include <cstdio>
#include <format>
#include <string_view>

namespace logs {

// Same enumerator names and order as boost::log::trivial::severity_level, so
// Wolf's call sites compile unchanged.
enum severity_level { trace, debug, info, warning, error, fatal };

inline std::string_view name(severity_level level) {
  switch (level) {
  case trace:
    return "TRACE";
  case debug:
    return "DEBUG";
  case info:
    return "INFO";
  case warning:
    return "WARN";
  case error:
    return "ERROR";
  case fatal:
    return "FATAL";
  }
  return "";
}

/**
 * @brief writes one line to stderr
 *
 * Never pass certificates, keys, AES keys or IVs here: the server's log is not
 * a place for them.
 */
template <typename... Args> inline void log(severity_level lvl, std::string_view format_str, Args &&...args) {
  const auto line = std::vformat(format_str, std::make_format_args(args...));
  std::fprintf(stderr, "%-5s | %s\n", name(lvl).data(), line.c_str());
}

} // namespace logs
