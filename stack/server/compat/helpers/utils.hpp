// Ours, not copied: the two names Wolf's `moonlight/control.hpp` uses from Wolf's
// `src/core/src/platforms/all/helpers/helpers/utils.hpp`.
//
// Wolf's platform helpers drag in range-v3, boost::json and its logger for a page
// of string rewriting; the protocol header only needs `netfloat`, the wire form of
// a coordinate. Replaced by that and nothing else (the same way
// `compat/helpers/logger.hpp` replaces Wolf's logger).
#pragma once

#include <boost/endian/conversion.hpp>
#include <cstdint>

namespace utils {

/// netfloat is a little-endian float in byte form, for network transmission.
using netfloat = std::uint8_t[4];

/// The float a little-endian netfloat holds.
inline float from_netfloat(const netfloat &value) {
  return boost::endian::endian_load<float, sizeof(float), boost::endian::order::little>(value);
}

} // namespace utils
