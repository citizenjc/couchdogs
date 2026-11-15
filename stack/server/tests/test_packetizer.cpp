// Couchdogs' Moonlight packetizer (M6a Task 5): the RTP packets, FEC and audio
// encryption a Moonlight client expects, on plain buffers.
//
// Cases ported from Wolf (games-on-whales/wolf, MIT) tests/testGSTPlugin.cpp at
// dfbcda0, with Wolf's input bytes and Wolf's expected values:
//
//   "Encrypt GstBuffer"           -> "Encrypt gst buffer" (derive_iv and AES-CBC)
//   "RTP VIDEO Splits"            -> "RTP video splits" (and its Multi block FEC
//                                    section, "RTP video splits into FEC blocks
//                                    above 90 packets")
//   "Create RTP VIDEO packets"    -> "Create RTP video packets" (headers, FEC fields,
//                                    REED SOLOMON sections)
//   "Audio RTP packet creation"   -> "Audio RTP packet creation" (headers, timestamps,
//                                    the two FEC packets, REED SOLOMON section)
//   "Audio RTP without encryption" -> "Audio RTP without encryption"
//
// Changes: Wolf's GstBuffer helpers, its gst_init fixture and its refcount
// assertions are gone (a packet here owns no reference). Wolf's Multi block FEC
// section fed generate_rtp_packets a payload with no short header (11 packets) and
// told generate_fec_multi_blocks there were 12, which gave 17 packets from blocks of
// 4, 4 and 3. Our one entry point always prepends the short header and only splits
// into three blocks above 90 payload packets, so that case keeps Wolf's 17-packet
// count and its "Never go" payload from a frame 8 bytes shorter, and the three-block
// path itself is exercised in the same case by the 100-packet frame that reaches it.
// The audio FEC shards are reassembled from the returned packets instead of read out
// of the element's buffer: a parity packet carries the shard from the RTP header
// offset on, so the shard's first 12 bytes are not sent and are zero here, which is
// why the comparison starts at the RTP header length as Wolf's did. Wolf's "IV that
// isn't a number" case is not portable: our key id is a uint32 and has nothing to
// parse. The empty frame, one-payload frame, wrapped sequence numbers (with FEC on and
// off), refused packet size and byte-for-byte packet layout are our cases.

#include <catch2/catch_message.hpp>
#include <catch2/catch_test_macros.hpp>

#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <stdexcept>
#include <string>
#include <vector>

#include <boost/endian/conversion.hpp>
#include <crypto/crypto.hpp>
#include <moonlight/fec.hpp>
#include <packetizer.hpp>

using namespace std::string_literals;

using couchdogs::AudioPacketizer;
using couchdogs::Packet;
using couchdogs::VideoPacketizer;

namespace {

/// Wolf's test fixture called moonlight::fec::init() before every case; nanors
/// needs it once, and this does it before any case that encodes or decodes.
struct FecFixture {
  FecFixture() { moonlight::fec::init(); }
};

/// Reads a wire struct out of a packet. Wolf cast packet memory instead; memcpy
/// avoids depending on the vector's alignment.
template <typename T> T field(const Packet &packet, std::size_t offset = 0) {
  T value{};
  std::memcpy(&value, packet.data() + offset, sizeof(T));
  return value;
}

std::span<const uint8_t> bytes_of(const std::string &text) {
  return {reinterpret_cast<const uint8_t *>(text.data()), text.size()};
}

std::string tail_of(const Packet &packet, std::size_t offset) {
  return {packet.begin() + static_cast<std::ptrdiff_t>(offset), packet.end()};
}

std::string hex_of(const Packet &packet) {
  static constexpr std::string_view digits = "0123456789abcdef";
  std::string out;
  out.reserve(packet.size() * 2);
  for (const auto byte : packet) {
    out.push_back(digits[byte >> 4]);
    out.push_back(digits[byte & 0x0f]);
  }
  return out;
}

/// The payload of Wolf's "RTP VIDEO Splits" case.
const std::string kSplitPayload = "Never gonna give you up\n"
                                  "Never gonna let you down\n"
                                  "Never gonna run around and desert you\n"
                                  "Never gonna make you cry\n"
                                  "Never gonna say goodbye\n"
                                  "Never gonna tell a lie and hurt you";

/// The payload of Wolf's audio cases.
const std::string kOpusPayload = "TUNZ TUNZ TUMP TUMP!";
const std::string kWolfAesKey = "0123456789012345";

} // namespace

TEST_CASE_METHOD(FecFixture, "Encrypt gst buffer", "[packetizer]") {
  // Wolf's case: key "0123456789012345", IV "12345678" (a decimal string it parsed).
  const std::uint32_t key_id = 12345678;
  auto iv = couchdogs::derive_iv(key_id, 0);
  REQUIRE(std::string(iv.begin(), iv.end()) ==
          "\000\274aN\000\000\000\000\000\000\000\000\000\000\000\000"s);

  const std::string payload = "$A PAYLOAD";
  const std::string iv_string(iv.begin(), iv.end());
  auto encrypted = crypto::aes_encrypt_cbc(payload, kWolfAesKey, iv_string, true);
  REQUIRE(encrypted != payload);
  REQUIRE(crypto::aes_decrypt_cbc(encrypted, kWolfAesKey, iv_string, true) == payload);

  // The IV is the key id plus the packet's sequence number, big endian, once.
  auto next_iv = couchdogs::derive_iv(key_id, 1);
  REQUIRE(std::string(next_iv.begin(), next_iv.end()) ==
          "\000\274aO\000\000\000\000\000\000\000\000\000\000\000\000"s);
  // Wolf added a uint32 and an int; the sum wraps, it does not widen.
  REQUIRE(couchdogs::derive_iv(0xFFFFFFFFu, 1).at(0) == 0);
  REQUIRE(couchdogs::derive_iv(0xFFFFFFFFu, 1).at(3) == 0);
}

TEST_CASE_METHOD(FecFixture, "RTP video splits", "[packetizer]") {
  // Wolf's case: payload_size 32, 50% FEC, no padding.
  VideoPacketizer packetizer(32, 50, 2, /*add_padding=*/false);
  auto packets = packetizer.packetize(bytes_of(kSplitPayload), /*idr=*/true);

  const auto payload_packets = static_cast<int>(
      std::ceil(static_cast<double>(kSplitPayload.size() + sizeof(couchdogs::VideoShortHeader)) /
                (32.0 - couchdogs::kMaxRtpHeaderSize)));
  const auto fec_packets = static_cast<int>(std::ceil(payload_packets * (50 / 100.0)));
  REQUIRE(payload_packets == 12);
  REQUIRE(fec_packets == 6);
  REQUIRE(packets.size() == static_cast<std::size_t>(payload_packets + fec_packets));

  // The payload comes back out: the first payload packet starts with the short
  // header, and the rest of the frame follows it.
  std::string returned;
  for (int i = 0; i < payload_packets; ++i) {
    const auto offset = sizeof(couchdogs::VideoRtpHeaders) +
                        (i == 0 ? sizeof(couchdogs::VideoShortHeader) : std::size_t{0});
    returned += tail_of(packets.at(static_cast<std::size_t>(i)), offset);
  }
  REQUIRE(returned == kSplitPayload);
}

TEST_CASE_METHOD(FecFixture, "RTP video splits into FEC blocks above 90 packets", "[packetizer]") {
  // Wolf's "Multi block FEC" section, first as it measured it: an 11-packet frame
  // comes back as 12 + 6 - 1 packets, its first payload starting at "Never go". Wolf
  // called generate_rtp_packets on a buffer with no short header (11 packets) and
  // generate_fec_multi_blocks with data_shards 12, so its three blocks held 4, 4 and
  // 3 packets; our entry point encodes 11 packets as one block, which is 11 + 6 by
  // the same arithmetic. Eight bytes fewer give the same 11 packets here.
  VideoPacketizer splitter(32, 50, 2, /*add_padding=*/false);
  const auto small_frame = std::string_view(kSplitPayload).substr(0, kSplitPayload.size() - 8);
  auto small = splitter.packetize(
      std::span<const uint8_t>(reinterpret_cast<const uint8_t *>(small_frame.data()), small_frame.size()), true);
  REQUIRE(small.size() == static_cast<std::size_t>(12 + 6 - 1));
  REQUIRE(small.size() == 17u);
  REQUIRE(tail_of(small.at(0), sizeof(couchdogs::VideoRtpHeaders) + sizeof(couchdogs::VideoShortHeader)) ==
          "Never go");

  // The three-block path itself needs more than 90 payload packets. Moonlight's LAN
  // packet size and FEC: 100 payload packets become blocks of 34, 34 and 32 with 7
  // parity packets each.
  VideoPacketizer packetizer(1392, 20, 2, /*add_padding=*/true);
  constexpr int chunk = 1392 - couchdogs::kMaxRtpHeaderSize;
  const std::vector<uint8_t> frame(static_cast<std::size_t>(100 * chunk) - sizeof(couchdogs::VideoShortHeader), 0x5A);
  auto packets = packetizer.packetize(frame, /*idr=*/true);

  REQUIRE(packets.size() == static_cast<std::size_t>(41 + 41 + 39));
  for (const auto &packet : packets) {
    REQUIRE(packet.size() == 1392u + sizeof(moonlight::NV_VIDEO_PACKET));
  }

  // Each block marks itself ((block index << 4) | 2 << 6) and its sequence numbers
  // keep running across the blocks.
  REQUIRE(field<couchdogs::VideoRtpHeaders>(packets.at(0)).packet.multiFecBlocks == 128);
  REQUIRE(field<couchdogs::VideoRtpHeaders>(packets.at(41)).packet.multiFecBlocks == 144);
  REQUIRE(field<couchdogs::VideoRtpHeaders>(packets.at(82)).packet.multiFecBlocks == 160);
  REQUIRE(boost::endian::big_to_native(field<couchdogs::VideoRtpHeaders>(packets.at(41)).rtp.sequenceNumber) == 41);
  REQUIRE(boost::endian::big_to_native(field<couchdogs::VideoRtpHeaders>(packets.at(82)).rtp.sequenceNumber) == 82);
  REQUIRE(boost::endian::big_to_native(field<couchdogs::VideoRtpHeaders>(packets.at(120)).rtp.sequenceNumber) == 120);
  // A block's shards are its own data packets and parity packets: a lost packet in
  // the first block is reconstructed from that block alone.
  const auto block_size = packets.at(0).size();
  std::vector<uint8_t> flat;
  for (std::size_t i = 0; i < 41; ++i) {
    flat.insert(flat.end(), packets.at(i).begin(), packets.at(i).end());
  }
  std::vector<uint8_t *> shard_ptrs(41);
  for (std::size_t i = 0; i < shard_ptrs.size(); ++i) {
    shard_ptrs[i] = flat.data() + i * block_size;
  }
  std::vector<uint8_t> missing(block_size);
  shard_ptrs[0] = missing.data();
  std::vector<uint8_t> marks(41, 0);
  marks[0] = 1;
  auto rs = moonlight::fec::create(34, 7);
  REQUIRE(moonlight::fec::decode(rs.get(), shard_ptrs.data(), marks.data(), 41, static_cast<int>(block_size)) == 0);
  REQUIRE(std::equal(missing.begin() + static_cast<std::ptrdiff_t>(sizeof(couchdogs::VideoRtpHeaders)),
                     missing.end(),
                     packets.at(0).begin() + static_cast<std::ptrdiff_t>(sizeof(couchdogs::VideoRtpHeaders))));
}

TEST_CASE_METHOD(FecFixture, "Create RTP video packets", "[packetizer]") {
  // Wolf's case: payload_size 10 + the 16 bytes Moonlight reserves (so 10 payload
  // bytes), 50% FEC, padding on.
  VideoPacketizer packetizer(10 + couchdogs::kMaxRtpHeaderSize, 50, 2, /*add_padding=*/true);
  const std::string payload = "$A PAYLOAD";
  auto packets = packetizer.packetize(bytes_of(payload), /*idr=*/true);

  // 10 bytes of payload plus the 8-byte short header is two packets; the two
  // minimum parity packets follow, and every packet is padded to
  // payload_size + NV_VIDEO_PACKET.
  const auto packet_size = static_cast<std::size_t>(10 + couchdogs::kMaxRtpHeaderSize) +
                           sizeof(moonlight::NV_VIDEO_PACKET);
  REQUIRE(packets.size() == 4u);
  for (const auto &packet : packets) {
    REQUIRE(packet.size() == packet_size);
  }

  SECTION("First data packet") {
    auto headers = field<couchdogs::VideoRtpHeaders>(packets.at(0));
    REQUIRE(headers.packet.flags == couchdogs::kFlagContainsPicData + couchdogs::kFlagSof);
    REQUIRE(headers.packet.frameIndex == 0);
    REQUIRE(headers.packet.streamPacketIndex == 0);
    REQUIRE(headers.rtp.sequenceNumber == boost::endian::native_to_big<uint16_t>(0));

    auto short_header = field<couchdogs::VideoShortHeader>(packets.at(0), sizeof(couchdogs::VideoRtpHeaders));
    REQUIRE(short_header.frame_type == 2);
    REQUIRE(short_header.header_type == 1);
    REQUIRE(short_header.last_payload_len == 8);

    REQUIRE(tail_of(packets.at(0), sizeof(couchdogs::VideoRtpHeaders) + sizeof(couchdogs::VideoShortHeader)) ==
            "$A"s);
  }

  SECTION("Second data packet") {
    auto headers = field<couchdogs::VideoRtpHeaders>(packets.at(1));
    REQUIRE(headers.packet.flags == couchdogs::kFlagContainsPicData + couchdogs::kFlagEof);
    REQUIRE(headers.packet.frameIndex == 0);
    REQUIRE(headers.packet.streamPacketIndex == 0x100);
    REQUIRE(headers.rtp.sequenceNumber == boost::endian::native_to_big<uint16_t>(1));

    REQUIRE(tail_of(packets.at(1), sizeof(couchdogs::VideoRtpHeaders)) == " PAYLOAD\0\0"s);
  }

  SECTION("FEC information") {
    // fecInfo is (shard index << 12) | (data shards << 22) | (fec percentage << 4):
    // two data packets at 50% and a minimum of two parity packets moved the told
    // percentage to 100.
    REQUIRE(field<couchdogs::VideoRtpHeaders>(packets.at(0)).packet.fecInfo == 8390208u);
    REQUIRE(field<couchdogs::VideoRtpHeaders>(packets.at(1)).packet.fecInfo == 8394304u);
    REQUIRE(field<couchdogs::VideoRtpHeaders>(packets.at(2)).packet.fecInfo == 8398400u);
    REQUIRE(field<couchdogs::VideoRtpHeaders>(packets.at(3)).packet.fecInfo == 8402496u);
    for (const auto &packet : packets) {
      REQUIRE(field<couchdogs::VideoRtpHeaders>(packet).packet.multiFecBlocks == 0);
      REQUIRE(field<couchdogs::VideoRtpHeaders>(packet).packet.multiFecFlags == 0x10);
      REQUIRE(field<couchdogs::VideoRtpHeaders>(packet).packet.frameIndex == 0);
    }
    REQUIRE(boost::endian::big_to_native(field<couchdogs::VideoRtpHeaders>(packets.at(2)).rtp.sequenceNumber) == 2);
    REQUIRE(boost::endian::big_to_native(field<couchdogs::VideoRtpHeaders>(packets.at(3)).rtp.sequenceNumber) == 3);
  }

  SECTION("FEC parity bytes") {
    // The parity bytes are checked against an independent implementation of what
    // Wolf's FEC computes: GF(2^8) with polynomial 0x11d, and nanors' matrix
    // p[j][i] = INV[(parity shards + i) ^ j], over the two payload packets above
    // (each 42 bytes), with the FEC fields Wolf rewrites patched in afterwards. The
    // payload packet bytes are pinned by "RTP video packet layout".
    REQUIRE(hex_of(packets.at(2)) ==
            "9000000200000000000000000000000000f40000000000008d00100040268000"
            "65303f36cbce3f3c12ae");
    REQUIRE(hex_of(packets.at(3)) ==
            "90000003000000000000000000000000008e0000000000008c00100040368000"
            "e428ae57d5a9ae221c3f");
  }

  SECTION("REED SOLOMON") {
    constexpr int data_shards = 2;
    constexpr int parity_shards = 2;
    constexpr int total_shards = data_shards + parity_shards;
    const auto rtp_packet_size = static_cast<int>(packet_size);

    std::vector<uint8_t> flat;
    for (const auto &packet : packets) {
      flat.insert(flat.end(), packet.begin(), packet.end());
    }
    const auto unchanged = flat;

    std::vector<uint8_t *> shard_ptrs(total_shards);
    for (int shard = 0; shard < total_shards; ++shard) {
      shard_ptrs[static_cast<std::size_t>(shard)] = flat.data() + shard * rtp_packet_size;
    }
    auto rs = moonlight::fec::create(data_shards, parity_shards);

    SECTION("If no packet is marked nothing changes") {
      std::vector<uint8_t> marks = {0, 0, 0, 0};
      REQUIRE(moonlight::fec::decode(
                  rs.get(), shard_ptrs.data(), marks.data(), total_shards, rtp_packet_size) == 0);
      REQUIRE(flat == unchanged);
    }

    SECTION("A lost data packet is reconstructed") {
      std::vector<uint8_t> missing(static_cast<std::size_t>(rtp_packet_size));
      shard_ptrs[0] = missing.data();
      std::vector<uint8_t> marks = {1, 0, 0, 0};
      REQUIRE(moonlight::fec::decode(
                  rs.get(), shard_ptrs.data(), marks.data(), total_shards, rtp_packet_size) == 0);

      // Wolf's comment: the parity packets' header bytes were overwritten after
      // encoding, so only the payload can be compared.
      const auto payload_size = static_cast<std::size_t>(10);
      const auto header_size = sizeof(couchdogs::VideoRtpHeaders);
      REQUIRE(std::equal(missing.begin() + static_cast<std::ptrdiff_t>(header_size),
                         missing.begin() + static_cast<std::ptrdiff_t>(header_size + payload_size),
                         packets.at(0).begin() + static_cast<std::ptrdiff_t>(header_size)));
    }
  }
}

TEST_CASE_METHOD(FecFixture, "Audio RTP packet creation", "[packetizer]") {
  std::array<uint8_t, 16> key{};
  std::memcpy(key.data(), kWolfAesKey.data(), key.size());
  AudioPacketizer packetizer(/*encrypt=*/true, key, 12345678, /*packet_duration_ms=*/5);

  // Four packets: the first three are data only, the fourth also brings the block's
  // two parity packets.
  std::vector<Packet> data_packets;
  std::vector<Packet> fec_packets;
  for (std::uint16_t sequence = 1; sequence <= 4; ++sequence) {
    auto packets = packetizer.packetize(bytes_of(kOpusPayload));
    REQUIRE(packetizer.sequence_number() == sequence);
    if (sequence < 4) {
      REQUIRE(packets.size() == 1u);
    } else {
      // One data packet plus two parity packets.
      REQUIRE(packets.size() == 3u);
    }

    auto headers = field<couchdogs::AudioRtpHeaders>(packets.at(0));
    REQUIRE(headers.rtp.ssrc == 0);
    REQUIRE(headers.rtp.packetType == couchdogs::kAudioOpusPayloadType);
    REQUIRE(headers.rtp.header == 0x80);
    REQUIRE(boost::endian::big_to_native(headers.rtp.sequenceNumber) == sequence - 1);
    REQUIRE(boost::endian::big_to_native(headers.rtp.timestamp) == static_cast<std::uint32_t>((sequence - 1) * 5));

    // The payload is AES-128-CBC under the IV of the packet's own sequence number.
    auto iv = couchdogs::derive_iv(12345678, sequence - 1);
    REQUIRE(crypto::aes_decrypt_cbc(tail_of(packets.at(0), sizeof(couchdogs::AudioRtpHeaders)),
                                    kWolfAesKey,
                                    std::string(iv.begin(), iv.end()),
                                    true) == kOpusPayload);
    data_packets.push_back(packets.at(0));

    if (sequence == 4) {
      fec_packets.assign(packets.begin() + 1, packets.end());

      for (std::uint8_t shard = 0; shard < couchdogs::kAudioFecShards; ++shard) {
        auto fec = field<couchdogs::AudioFecPacket>(fec_packets.at(shard));
        REQUIRE(fec.rtp.ssrc == 0);
        REQUIRE(fec.rtp.packetType == couchdogs::kAudioFecPayloadType);
        REQUIRE(fec.rtp.header == 0x80);
        REQUIRE(fec.rtp.timestamp == 0);
        // Wolf numbers the parity packets from the current one, so they collide with
        // the data packet's own number and the next one.
        REQUIRE(boost::endian::big_to_native(fec.rtp.sequenceNumber) == 3 + shard);
        REQUIRE(fec.fec_header.payload_type == couchdogs::kAudioOpusPayloadType);
        REQUIRE(fec.fec_header.ssrc == 0);
        REQUIRE(fec.fec_header.fec_shard_index == shard);
        REQUIRE(boost::endian::big_to_native(fec.fec_header.base_sequence_number) == 0);
        REQUIRE(fec.fec_header.base_timestamp == 0);
      }
    }
  }

  SECTION("FEC parity bytes") {
    // Checked against an independent implementation: AES-128-CBC for the four data
    // packets, then the OpenFEC matrix Wolf installs (77 40 38 0e / c7 a7 0d 6c) over
    // them, sent from the RTP header offset on as Wolf sends it.
    REQUIRE(fec_packets.size() == 2u);
    REQUIRE(hex_of(fec_packets.at(0)) ==
            "807f000300000000000000000061000000000000000000005d018442990a35b7542749a4f0862845"
            "dfe0d67cb813b27d5b0faf94ddd3e5a7");
    // Both parity packets carry the block's base: Wolf took it from the block's last
    // sequence number (3), not from each packet's own.
    REQUIRE(hex_of(fec_packets.at(1)) ==
            "807f00040000000000000000016100000000000000000000b826b81899fd2be0969b8336fca126be"
            "9b3878a485cf83b0ddf326790fcb8f37");
  }

  SECTION("REED SOLOMON") {
    REQUIRE(fec_packets.size() == 2u);
    const auto packet_size = static_cast<int>(data_packets.at(3).size());
    REQUIRE(packet_size == static_cast<int>(sizeof(couchdogs::AudioRtpHeaders) + 32)); // AES padded 20 bytes

    // Wolf's six shards, rebuilt from the packets: a parity packet carries the
    // shard from its RTP header offset on, and the shard's first 12 bytes are not
    // sent.
    std::vector<std::vector<uint8_t>> shards(couchdogs::kAudioTotalShards);
    for (std::size_t i = 0; i < shards.size(); ++i) {
      if (i < static_cast<std::size_t>(couchdogs::kAudioDataShards)) {
        shards[i] = data_packets.at(i);
      } else {
        const auto &fec = fec_packets.at(i - static_cast<std::size_t>(couchdogs::kAudioDataShards));
        shards[i].assign(sizeof(couchdogs::AudioRtpHeaders), 0);
        shards[i].insert(shards[i].end(), fec.begin() + sizeof(couchdogs::AudioFecPacket), fec.end());
      }
      REQUIRE(shards[i].size() == static_cast<std::size_t>(packet_size));
    }

    std::vector<uint8_t *> shard_ptrs(couchdogs::kAudioTotalShards);
    for (std::size_t i = 0; i < shards.size(); ++i) {
      shard_ptrs[i] = shards[i].data();
    }
    // Wolf replaced nanors' parity matrix with OpenFEC's for audio, so the client's
    // decoder has to use the same matrix to reconstruct.
    auto rs = moonlight::fec::create(couchdogs::kAudioDataShards, couchdogs::kAudioFecShards);
    std::memcpy(rs->p, couchdogs::kAudioFecParity.data(), couchdogs::kAudioFecParity.size());

    SECTION("If no packet is marked nothing changes") {
      std::vector<uint8_t> marks(couchdogs::kAudioTotalShards, 0);
      REQUIRE(moonlight::fec::decode(rs.get(),
                                     shard_ptrs.data(),
                                     marks.data(),
                                     couchdogs::kAudioTotalShards,
                                     packet_size) == 0);
    }

    SECTION("A lost data packet is reconstructed") {
      std::vector<uint8_t> missing(static_cast<std::size_t>(packet_size));
      shard_ptrs[0] = missing.data();
      std::vector<uint8_t> marks(couchdogs::kAudioTotalShards, 0);
      marks[0] = 1;
      REQUIRE(moonlight::fec::decode(rs.get(),
                                     shard_ptrs.data(),
                                     marks.data(),
                                     couchdogs::kAudioTotalShards,
                                     packet_size) == 0);

      // Wolf compared from the RTP header length on, which is where the parity
      // payload starts; the shard's first 12 bytes are not on the wire.
      REQUIRE(std::equal(missing.begin() + static_cast<std::ptrdiff_t>(sizeof(couchdogs::AudioRtpHeaders)),
                         missing.end(),
                         data_packets.at(0).begin() +
                             static_cast<std::ptrdiff_t>(sizeof(couchdogs::AudioRtpHeaders))));
    }
  }
}

TEST_CASE_METHOD(FecFixture, "Audio RTP without encryption", "[packetizer]") {
  const std::array<uint8_t, 16> no_key{};
  AudioPacketizer packetizer(/*encrypt=*/false, no_key, 0, 5);

  auto packets = packetizer.packetize(bytes_of(kOpusPayload));
  REQUIRE(packets.size() == 1u);
  REQUIRE(packetizer.sequence_number() == 1);

  auto headers = field<couchdogs::AudioRtpHeaders>(packets.at(0));
  REQUIRE(headers.rtp.ssrc == 0);
  REQUIRE(headers.rtp.packetType == couchdogs::kAudioOpusPayloadType);
  REQUIRE(headers.rtp.header == 0x80);
  REQUIRE(headers.rtp.sequenceNumber == 0);
  REQUIRE(headers.rtp.timestamp == 0);

  REQUIRE(tail_of(packets.at(0), sizeof(couchdogs::AudioRtpHeaders)) == kOpusPayload);
}

TEST_CASE("RTP video edge cases", "[packetizer]") {
  // Moonlight's LAN defaults: a 1392-byte packet, 20% FEC, at least two parity
  // packets.
  SECTION("An empty frame is one padded packet, as in Wolf") {
    VideoPacketizer packetizer(1392, 20, 2, /*add_padding=*/true);
    auto packets = packetizer.packetize({}, /*idr=*/true);

    // Wolf's prepend_video_header wrote its 8 bytes anyway and its splitter made one
    // packet out of them; 20% of one packet rounded up to the two minimum parity
    // packets.
    REQUIRE(packets.size() == 3u);
    REQUIRE(packets.at(0).size() == 1392u + sizeof(moonlight::NV_VIDEO_PACKET));
    auto headers = field<couchdogs::VideoRtpHeaders>(packets.at(0));
    REQUIRE(headers.packet.flags == couchdogs::kFlagContainsPicData + couchdogs::kFlagSof + couchdogs::kFlagEof);
    auto short_header = field<couchdogs::VideoShortHeader>(packets.at(0), sizeof(couchdogs::VideoRtpHeaders));
    REQUIRE(short_header.frame_type == 2);
    REQUIRE(short_header.last_payload_len == 8);
    // The short header's 8 bytes and nothing else, then zero padding.
    REQUIRE(std::all_of(packets.at(0).begin() + static_cast<std::ptrdiff_t>(sizeof(couchdogs::VideoRtpHeaders) + 8),
                        packets.at(0).end(),
                        [](uint8_t byte) { return byte == 0; }));
  }

  SECTION("A frame of exactly one payload is one packet") {
    VideoPacketizer packetizer(1392, 0, 0, /*add_padding=*/true);
    const auto chunk = 1392 - couchdogs::kMaxRtpHeaderSize;
    const std::vector<uint8_t> frame(static_cast<std::size_t>(chunk) - sizeof(couchdogs::VideoShortHeader), 0xAB);
    auto packets = packetizer.packetize(frame, /*idr=*/false);
    REQUIRE(packets.size() == 1u);
    REQUIRE(packets.at(0).size() == 1392u + sizeof(moonlight::NV_VIDEO_PACKET));
    // full_size % (payload_size - NV_VIDEO_PACKET) is 0, which Wolf turns into the
    // full payload length rather than zero.
    REQUIRE(field<couchdogs::VideoShortHeader>(packets.at(0), sizeof(couchdogs::VideoRtpHeaders)).last_payload_len ==
            chunk);
    REQUIRE(field<couchdogs::VideoShortHeader>(packets.at(0), sizeof(couchdogs::VideoRtpHeaders)).frame_type == 1);

    // One byte more needs a second packet, and the short header still reports the
    // final payload's one byte.
    const std::vector<uint8_t> larger(frame.size() + 1, 0xAB);
    auto two = packetizer.packetize(larger, /*idr=*/false);
    REQUIRE(two.size() == 2u);
    REQUIRE(two.at(1).size() == 1392u + sizeof(moonlight::NV_VIDEO_PACKET));
    REQUIRE(field<couchdogs::VideoShortHeader>(two.at(0), sizeof(couchdogs::VideoRtpHeaders)).last_payload_len == 1);
  }

  SECTION("A packet size Wolf would have divided by zero is refused") {
    REQUIRE_THROWS_AS(VideoPacketizer(16, 20, 2), std::invalid_argument);
    REQUIRE_NOTHROW(VideoPacketizer(17, 20, 2));
    REQUIRE_THROWS_AS(VideoPacketizer(1392, 101, 2), std::invalid_argument);
    REQUIRE_THROWS_AS(VideoPacketizer(1392, 20, 256), std::invalid_argument);
  }
}

TEST_CASE("RTP video packet layout", "[packetizer]") {
  // Hand-derived from Moonlight's packet layout, not recorded from Wolf: it pins the
  // byte order of every field (the RTP header big endian, the NV_VIDEO_PACKET fields
  // in host order, last_payload_len little endian) and the zeroed reserved bytes that
  // Wolf's own tests only checked field by field.
  VideoPacketizer packetizer(10 + couchdogs::kMaxRtpHeaderSize, 0, 0, /*add_padding=*/true);
  auto packets = packetizer.packetize(bytes_of("$A PAYLOAD"), /*idr=*/true);
  REQUIRE(packets.size() == 2u);

  REQUIRE(hex_of(packets.at(0)) ==
          // RTP: 0x80 | extension, type 0, sequence 0, timestamp 0, ssrc 0.
          "900000000000000000000000"
          // reserved, streamPacketIndex 0, frameIndex 0.
          "000000000000000000000000"
          // flags (data + start of frame), reserved, multiFecFlags, multiFecBlocks.
          "05001000"
          // fecInfo: 0 shards, 2 packets, no FEC percentage.
          "00008000"
          // short header: type 1, frame type 2, last payload length 8 (little endian).
          "0100000208000000"
          // The payload's first two bytes, "$A".
          "2441");

  REQUIRE(hex_of(packets.at(1)) ==
          // RTP: sequence 1.
          "900000010000000000000000"
          // reserved, streamPacketIndex 1 << 8, frameIndex 0.
          "000000000001000000000000"
          // flags (data + end of frame), reserved, multiFecFlags, multiFecBlocks.
          "03001000"
          // fecInfo: 1 shard, 2 packets.
          "00108000"
          // " PAYLOAD", then two bytes of padding.
          "205041594c4f4144"
          "0000");
}

TEST_CASE("RTP video sequence numbers wrap at 65535", "[packetizer]") {
  // Two paths: FEC off (one packet per frame) and FEC on at Moonlight's 20% with a
  // minimum of two parity packets (three sequence numbers per frame, which is what
  // the server actually sends; rtsp.cpp fixes the percentage at 20). Wolf advanced
  // the counter only on the FEC path, so the second case is where our behaviour
  // differs from its (see packetizer.hpp).
  const std::array<uint8_t, 1> frame{0xAB};

  SECTION("Without FEC, 65536 frames take the counter round") {
    VideoPacketizer packetizer(1392, 0, 0, /*add_padding=*/true);

    std::vector<Packet> last_three;
    for (std::uint32_t i = 0; i < 65537; ++i) {
      auto packets = packetizer.packetize(frame, /*idr=*/true);
      REQUIRE(packets.size() == 1u);
      if (i >= 65534) {
        last_three.push_back(packets.at(0));
      }
    }

    REQUIRE(packetizer.sequence_number() == 65537u);
    REQUIRE(packetizer.frame_number() == 65537u);

    REQUIRE(boost::endian::big_to_native(field<couchdogs::VideoRtpHeaders>(last_three.at(0)).rtp.sequenceNumber) ==
            65534);
    REQUIRE(boost::endian::big_to_native(field<couchdogs::VideoRtpHeaders>(last_three.at(1)).rtp.sequenceNumber) ==
            65535);
    // Wolf kept a uint32 counter and truncated only the wire field.
    REQUIRE(boost::endian::big_to_native(field<couchdogs::VideoRtpHeaders>(last_three.at(2)).rtp.sequenceNumber) == 0);
    REQUIRE(field<couchdogs::VideoRtpHeaders>(last_three.at(2)).packet.streamPacketIndex == (65536u << 8));
    REQUIRE(field<couchdogs::VideoRtpHeaders>(last_three.at(2)).packet.frameIndex == 65536u);
  }

  SECTION("With FEC, a frame takes three numbers and the counter wraps mid-frame") {
    VideoPacketizer packetizer(1392, 20, 2, /*add_padding=*/true);

    // Every frame is one payload packet plus the two minimum parity packets, so frame
    // i owns sequence numbers 3i, 3i+1 and 3i+2; frame 21845 owns 65535, 65536 and
    // 65537.
    std::vector<Packet> straddling;
    std::vector<Packet> after;
    for (std::uint32_t i = 0; i < 21847; ++i) {
      auto packets = packetizer.packetize(frame, /*idr=*/true);
      REQUIRE(packets.size() == 3u);
      if (i == 21845) {
        straddling = std::move(packets);
      } else if (i == 21846) {
        after = std::move(packets);
      }
    }

    REQUIRE(packetizer.sequence_number() == 21847u * 3u);
    REQUIRE(packetizer.frame_number() == 21847u);

    auto sequence_of = [](const Packet &packet) {
      return boost::endian::big_to_native(field<couchdogs::VideoRtpHeaders>(packet).rtp.sequenceNumber);
    };
    REQUIRE(sequence_of(straddling.at(0)) == 65535);
    REQUIRE(sequence_of(straddling.at(1)) == 0);
    REQUIRE(sequence_of(straddling.at(2)) == 1);
    REQUIRE(field<couchdogs::VideoRtpHeaders>(straddling.at(0)).packet.streamPacketIndex == (65535u << 8));
    REQUIRE(field<couchdogs::VideoRtpHeaders>(straddling.at(0)).packet.frameIndex == 21845u);

    // The next frame carries on from the wrapped number, not from the truncated one.
    REQUIRE(sequence_of(after.at(0)) == 2);
    REQUIRE(field<couchdogs::VideoRtpHeaders>(after.at(0)).packet.streamPacketIndex == (65538u << 8));
    REQUIRE(field<couchdogs::VideoRtpHeaders>(after.at(0)).packet.frameIndex == 21846u);
  }
}

TEST_CASE_METHOD(FecFixture, "RTP audio sequence numbers wrap at 65535", "[packetizer]") {
  const std::array<uint8_t, 16> no_key{};
  AudioPacketizer packetizer(/*encrypt=*/false, no_key, 0, 5);

  std::vector<Packet> packets;
  for (std::uint32_t i = 0; i < 65536; ++i) {
    packets = packetizer.packetize(bytes_of(kOpusPayload));
  }

  // Packet 65535 is the fourth of its block, so it also brought the parity packets,
  // and the counter wrapped to 0.
  REQUIRE(packetizer.sequence_number() == 0);
  REQUIRE(packets.size() == 3u);

  auto headers = field<couchdogs::AudioRtpHeaders>(packets.at(0));
  REQUIRE(boost::endian::big_to_native(headers.rtp.sequenceNumber) == 65535);
  REQUIRE(boost::endian::big_to_native(headers.rtp.timestamp) == 65535u * 5u);

  // Wolf's parity packets: the block's first sequence number is three back, and
  // their own numbers are the current one plus the shard index, truncated to 16
  // bits (so the second parity packet is number 0).
  auto first_fec = field<couchdogs::AudioFecPacket>(packets.at(1));
  REQUIRE(boost::endian::big_to_native(first_fec.rtp.sequenceNumber) == 65535);
  REQUIRE(boost::endian::big_to_native(first_fec.fec_header.base_sequence_number) == 65532);
  REQUIRE(boost::endian::big_to_native(first_fec.fec_header.base_timestamp) == 65532u * 5u);
  REQUIRE(boost::endian::big_to_native(field<couchdogs::AudioFecPacket>(packets.at(2)).rtp.sequenceNumber) == 0);
}
