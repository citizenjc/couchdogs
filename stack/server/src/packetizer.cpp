// Couchdogs' Moonlight packetizer (M6a Task 5). See packetizer.hpp for what it is
// and what changed from Wolf.
//
// Adapted from Wolf (games-on-whales/wolf, MIT) src/moonlight-server/gst-plugin/
// video.hpp, audio.hpp and utils.hpp at dfbcda0; changes: no GStreamer (the packets
// are std::vector<uint8_t>, so no GstBuffer is allocated, mapped or copied), the
// audio element's uninitialised shard buffers are zeroed, an audio packet that
// would have run past those buffers skips FEC, a packet size Wolf would have
// divided by zero is refused, the video sequence number advances with every frame
// even when FEC is off (see packetizer.hpp), and the fields are written through the
// same packed structs Wolf cast buffer memory to.

#include <packetizer.hpp>

#include <algorithm>
#include <array>
#include <cstring>
#include <format>
#include <mutex>
#include <stdexcept>
#include <string>
#include <string_view>
#include <utility>

#include <boost/endian/conversion.hpp>
#include <crypto/crypto.hpp>
#include <helpers/logger.hpp>

namespace couchdogs {
namespace {

constexpr auto kVideoRtpHeaderSize = static_cast<int>(sizeof(VideoRtpHeaders));
constexpr auto kShortHeaderSize = static_cast<int>(sizeof(VideoShortHeader));
constexpr auto kRtpHeaderSize = static_cast<int>(sizeof(moonlight::RTP_PACKET));
/// Wolf splits a frame's FEC into three blocks above this many payload packets
/// (its comment: above 100 data shards with a FEC percentage of 255, the shards
/// would not fit nanors' maximum).
constexpr int kMultiFecThreshold = 90;
constexpr int kMultiFecBlockCount = 3;
/// Wolf's last_block_index: (2 << 6), written into every block's multiFecBlocks.
constexpr int kMultiFecLastBlockIndex = 2 << 6;

/// Wolf's one-time nanors initialisation, which lived in its element's init.
void init_fec_once() {
  static std::once_flag once;
  std::call_once(once, [] { moonlight::fec::init(); });
}

/// Wolf's BLOCKS: one Reed-Solomon block for `data_shards` payload packets.
struct Blocks {
  int block_size;
  int data_shards;
  int parity_shards;
  int fec_percentage;
};

/// Wolf's determine_split: the block is as long as a full RTP packet, parity is
/// ceil(data_shards * fec_percentage / 100) raised to the client's minimum, and the
/// percentage the client is told is adjusted to whatever that came out as (integer
/// division, so it can differ from the percentage configured).
Blocks determine_split(int payload_size, int fec_percentage, int min_fec_packets, int data_shards) {
  const int block_size = payload_size + kVideoRtpHeaderSize - kMaxRtpHeaderSize;
  int parity_shards = (data_shards * fec_percentage + 99) / 100;
  int told_percentage = fec_percentage;

  if (parity_shards < min_fec_packets) {
    parity_shards = min_fec_packets;
    told_percentage = (100 * parity_shards) / data_shards;
  }

  return {.block_size = block_size,
          .data_shards = data_shards,
          .parity_shards = parity_shards,
          .fec_percentage = told_percentage};
}

/// Wolf's create_rtp_header for a payload packet: RTP header, then the
/// NV_VIDEO_PACKET Moonlight reads. The padded bytes stay zero, so the caller zeroes
/// the packet before this.
void write_payload_header(VideoRtpHeaders &headers,
                          uint32_t sequence_number,
                          uint32_t frame_number,
                          uint32_t stream_packet_index,
                          std::uint8_t flags,
                          int packet_index,
                          int total_packets) {
  headers.rtp.header = 0x80 | kFlagExtension;
  headers.rtp.packetType = 0;
  headers.rtp.sequenceNumber = boost::endian::native_to_big(static_cast<uint16_t>(sequence_number));
  headers.rtp.timestamp = 0;
  headers.rtp.ssrc = 0;

  headers.packet.streamPacketIndex = stream_packet_index;
  headers.packet.frameIndex = frame_number;
  headers.packet.flags = flags;
  headers.packet.reserved = 0;
  headers.packet.multiFecFlags = 0x10;
  headers.packet.multiFecBlocks = 0;
  headers.packet.fecInfo = static_cast<uint32_t>((packet_index << 12) | (total_packets << 22));
}

/// Wolf's update_fec_info: the fields it rewrote once the block was encoded, and
/// only those. On a parity packet the rest of the header area keeps the
/// Reed-Solomon bytes, which is what Wolf sent and why Moonlight's own FEC tests
/// compare payloads of reconstructed packets only.
void update_fec_info(VideoRtpHeaders &headers,
                     uint32_t sequence_number,
                     uint32_t frame_number,
                     int shard_index,
                     int data_shards,
                     int fec_percentage,
                     int block_index,
                     int last_block_index) {
  headers.packet.frameIndex = frame_number;
  headers.packet.fecInfo = static_cast<uint32_t>((shard_index << 12) | (data_shards << 22) | (fec_percentage << 4));
  headers.packet.multiFecBlocks = static_cast<uint8_t>((block_index << 4) | last_block_index);
  headers.packet.multiFecFlags = 0x10;

  headers.rtp.header = 0x80 | kFlagExtension;
  headers.rtp.sequenceNumber = boost::endian::native_to_big(static_cast<uint16_t>(sequence_number));
}

VideoRtpHeaders &headers_of(Packet &packet) {
  return *reinterpret_cast<VideoRtpHeaders *>(packet.data());
}

AudioRtpHeaders &headers_of_audio(Packet &packet) {
  return *reinterpret_cast<AudioRtpHeaders *>(packet.data());
}

void copy_bytes(const void *source, std::size_t size, std::uint8_t *destination) {
  if (size > 0) {
    std::memcpy(destination, source, size);
  }
}

} // namespace

std::array<uint8_t, 16> derive_iv(uint32_t key_id, uint32_t sequence) {
  std::array<uint8_t, 16> iv{};
  // Wolf wrote native_to_big(input_iv + cur_seq_number) over the first four bytes;
  // the rest of the IV is zero.
  const auto counter = boost::endian::native_to_big(key_id + sequence);
  std::memcpy(iv.data(), &counter, sizeof(counter));
  return iv;
}

// --- Video -------------------------------------------------------------------

VideoPacketizer::VideoPacketizer(int payload_size, int fec_percentage, int min_fec_packets, bool add_padding)
    : payload_size_(payload_size), fec_percentage_(fec_percentage), min_fec_packets_(min_fec_packets),
      add_padding_(add_padding) {
  // Wolf's element accepted 0 to 10240 and its splitter divided by
  // payload_size - MAX_RTP_HEADER_SIZE, which is undefined at 16 and below. A
  // Moonlight client negotiates 1024 or 1392, so refuse instead of crashing.
  if (payload_size_ <= kMaxRtpHeaderSize) {
    throw std::invalid_argument(
        std::format("payload size {} leaves no room for a video payload; it must be more than {}",
                    payload_size_,
                    kMaxRtpHeaderSize));
  }
  if (fec_percentage_ < 0 || fec_percentage_ > 100) {
    throw std::invalid_argument(std::format("FEC percentage {} is not between 0 and 100", fec_percentage_));
  }
  if (min_fec_packets_ < 0 || min_fec_packets_ > 255) {
    throw std::invalid_argument(std::format("minimum FEC packets {} is not between 0 and 255", min_fec_packets_));
  }
}

std::vector<Packet> VideoPacketizer::packetize(std::span<const uint8_t> frame, bool idr) {
  init_fec_once();

  // Wolf's prepend_video_header: the 8-byte short header, then the whole frame, is
  // what its splitter cut into payloads.
  const auto payloads_per_packet = static_cast<std::size_t>(payload_size_ - kMaxRtpHeaderSize);
  const auto full_size = static_cast<std::size_t>(kShortHeaderSize) + frame.size();
  // Wolf's std::ceil((float) full_size / payloads_per_packet); integer arithmetic so
  // a large frame cannot round the count.
  const auto data_packets = static_cast<int>((full_size + payloads_per_packet - 1) / payloads_per_packet);

  std::array<uint8_t, kShortHeaderSize> short_header{};
  {
    auto &header = *reinterpret_cast<VideoShortHeader *>(short_header.data());
    header.header_type = 0x01;
    header.frame_type = idr ? 0x02 : 0x01;
    // Wolf's last_payload_len: how much of the final payload is payload, with a
    // full payload reported as full rather than zero.
    const auto full_payload = static_cast<std::size_t>(payload_size_ - sizeof(moonlight::NV_VIDEO_PACKET));
    auto last_payload_len = full_size % full_payload;
    if (last_payload_len == 0) {
      last_payload_len = full_payload;
    }
    header.last_payload_len = boost::endian::native_to_little(static_cast<uint16_t>(last_payload_len));
  }

  std::vector<Packet> packets;
  if (fec_percentage_ > 0 && data_packets <= kMultiFecThreshold) {
    const auto blocks = determine_split(payload_size_, fec_percentage_, min_fec_packets_, data_packets);
    packets.reserve(static_cast<std::size_t>(data_packets + blocks.parity_shards));
  } else {
    packets.reserve(static_cast<std::size_t>(data_packets));
  }

  for (int packet_index = 0; packet_index < data_packets; ++packet_index) {
    const auto begin = static_cast<std::size_t>(packet_index) * payloads_per_packet;
    const auto remaining = full_size - begin;
    const auto payload_size = std::min(remaining, payloads_per_packet);
    const auto padding = (remaining < payloads_per_packet && add_padding_) ? payloads_per_packet - payload_size : 0;

    // One allocation per packet, of the exact size; Wolf built the same bytes from
    // three GstBuffers.
    packets.emplace_back(static_cast<std::size_t>(kVideoRtpHeaderSize) + payload_size + padding);
    auto &packet = packets.back();
    std::fill(packet.begin(), packet.end(), 0);

    std::uint8_t flags = kFlagContainsPicData;
    if (packet_index == 0) {
      flags |= kFlagSof;
    }
    if (packet_index == data_packets - 1) {
      flags |= kFlagEof;
    }
    const auto sequence_number = sequence_number_ + static_cast<uint32_t>(packet_index);
    write_payload_header(
        headers_of(packet), sequence_number, frame_number_, sequence_number << 8, flags, packet_index, data_packets);

    // The payload: the short header first, then the frame, starting at `begin`.
    auto *destination = packet.data() + kVideoRtpHeaderSize;
    std::size_t copied = 0;
    if (begin < short_header.size()) {
      copied = std::min(payload_size, short_header.size() - begin);
      copy_bytes(short_header.data() + begin, copied, destination);
    }
    if (copied < payload_size) {
      copy_bytes(frame.data() + (begin + copied - short_header.size()), payload_size - copied, destination + copied);
    }
  }

  if (fec_percentage_ == 0) {
    // Deviation from Wolf: its element advanced the counter only inside the two FEC
    // branches, so with FEC off every frame went out with the same sequence numbers.
    // A client tracks packets by that number, so we advance here too; the counter is
    // also what the stream layer reads for the next frame.
    sequence_number_ += static_cast<uint32_t>(data_packets);
    ++frame_number_;
    return packets;
  }

  if (data_packets <= kMultiFecThreshold) {
    encode_fec_block(packets, 0, data_packets, 0, /*last_block_index=*/0, sequence_number_);
    // Wolf advanced by the whole list, so a skipped block (too many shards) costs
    // only its data packets.
    for (auto &parity : parity_) {
      packets.push_back(std::move(parity));
    }
    sequence_number_ += static_cast<uint32_t>(packets.size());
  } else {
    // Wolf's generate_fec_multi_blocks: three blocks of ceil(data / 3) payload
    // packets, each encoded and followed by its own parity packets, with the
    // sequence number running across the blocks.
    const auto packets_per_block = (data_packets + kMultiFecBlockCount - 1) / kMultiFecBlockCount;
    std::vector<Packet> final_packets;
    {
      auto total = static_cast<std::size_t>(data_packets);
      for (int block_index = 0; block_index < kMultiFecBlockCount; ++block_index) {
        const int first = block_index * packets_per_block;
        const int last = std::min((block_index + 1) * packets_per_block, data_packets);
        if (first < last) {
          total += static_cast<std::size_t>(
              determine_split(payload_size_, fec_percentage_, min_fec_packets_, last - first).parity_shards);
        }
      }
      final_packets.reserve(total);
    }

    auto sequence_base = sequence_number_;
    for (int block_index = 0; block_index < kMultiFecBlockCount; ++block_index) {
      const int first = block_index * packets_per_block;
      const int last = std::min((block_index + 1) * packets_per_block, data_packets);
      if (first >= last) {
        continue;
      }
      encode_fec_block(
          packets, first, last, block_index, kMultiFecLastBlockIndex, sequence_base);
      for (int packet_index = first; packet_index < last; ++packet_index) {
        final_packets.push_back(std::move(packets[static_cast<std::size_t>(packet_index)]));
      }
      for (auto &parity : parity_) {
        final_packets.push_back(std::move(parity));
      }
      sequence_base += static_cast<uint32_t>((last - first) + static_cast<int>(parity_.size()));
    }
    sequence_number_ = sequence_base;
    packets = std::move(final_packets);
  }

  ++frame_number_;
  return packets;
}

void VideoPacketizer::encode_fec_block(std::vector<Packet> &packets,
                                       int first,
                                       int last,
                                       int block_index,
                                       int last_block_index,
                                       uint32_t sequence_base) {
  parity_.clear();
  const int data_shards = last - first;
  if (data_shards <= 0) {
    return;
  }

  const auto blocks = determine_split(payload_size_, fec_percentage_, min_fec_packets_, data_shards);
  const int nr_shards = blocks.data_shards + blocks.parity_shards;
  if (nr_shards > kVideoShardsMax) {
    // Wolf's warning and early return: it left the payload packets' FEC information
    // untouched and sent them without parity.
    logs::log(logs::warning,
              "frame too large for FEC: {} shards is more than the maximum of {}; sending it without parity",
              nr_shards,
              kVideoShardsMax);
    return;
  }

  // Wolf unfolded the payload packets into one buffer, padded a short last packet
  // with zeros and appended zeroed space for the parity shards.
  const auto block_size = static_cast<std::size_t>(blocks.block_size);
  shards_.assign(static_cast<std::size_t>(nr_shards) * block_size, 0);
  for (int shard = 0; shard < data_shards; ++shard) {
    const auto &packet = packets.at(static_cast<std::size_t>(first + shard));
    copy_bytes(packet.data(), packet.size(), shards_.data() + static_cast<std::size_t>(shard) * block_size);
  }

  std::array<uint8_t *, kVideoShardsMax> shard_ptrs{};
  for (int shard = 0; shard < nr_shards; ++shard) {
    shard_ptrs[static_cast<std::size_t>(shard)] = shards_.data() + static_cast<std::size_t>(shard) * block_size;
  }

  auto rs = moonlight::fec::create(blocks.data_shards, blocks.parity_shards);
  if (moonlight::fec::encode(rs.get(), shard_ptrs.data(), nr_shards, blocks.block_size) != 0) {
    logs::log(logs::warning, "error during video FEC encoding");
  }

  // Wolf updated the payload packets' FEC information only after encoding, so the
  // parity packets cover the pre-FEC headers.
  for (int shard = 0; shard < data_shards; ++shard) {
    update_fec_info(headers_of(packets.at(static_cast<std::size_t>(first + shard))),
                    sequence_base + static_cast<uint32_t>(shard),
                    frame_number_,
                    shard,
                    data_shards,
                    blocks.fec_percentage,
                    block_index,
                    last_block_index);
  }

  for (int shard = data_shards; shard < nr_shards; ++shard) {
    Packet parity(shards_.begin() + static_cast<std::ptrdiff_t>(static_cast<std::size_t>(shard) * block_size),
                  shards_.begin() + static_cast<std::ptrdiff_t>(static_cast<std::size_t>(shard + 1) * block_size));
    update_fec_info(headers_of(parity),
                    sequence_base + static_cast<uint32_t>(shard),
                    frame_number_,
                    shard,
                    data_shards,
                    blocks.fec_percentage,
                    block_index,
                    last_block_index);
    parity_.push_back(std::move(parity));
  }
}

// --- Audio -------------------------------------------------------------------

AudioPacketizer::AudioPacketizer(bool encrypt, std::array<uint8_t, 16> key, uint32_t key_id, int packet_duration_ms)
    : encrypt_(encrypt), key_(key), key_id_(key_id), packet_duration_ms_(packet_duration_ms) {
  if (packet_duration_ms_ < 0 || packet_duration_ms_ > 60) {
    throw std::invalid_argument(std::format("audio packet duration {} ms is not between 0 and 60", packet_duration_ms_));
  }

  init_fec_once();
  for (std::size_t shard = 0; shard < shard_ptrs_.size(); ++shard) {
    shard_ptrs_[shard] = shards_[shard].data();
  }
  // Wolf replaced nanors' parity matrix with OpenFEC's, because the two disagree
  // for four data shards and only OpenFEC's matches Nvidia's client.
  rs_ = moonlight::fec::create(kAudioDataShards, kAudioFecShards);
  std::memcpy(rs_->p, kAudioFecParity.data(), kAudioFecParity.size());
}

std::vector<Packet> AudioPacketizer::packetize(std::span<const uint8_t> opus) {
  // Wolf: every fourth packet closes a block of four.
  const bool time_to_fec = ((static_cast<uint32_t>(sequence_number_) + 1u) % kAudioDataShards) == 0;

  std::vector<Packet> packets;
  packets.reserve(time_to_fec ? 1u + kAudioFecShards : 1u);

  Packet packet;
  if (encrypt_) {
    const auto iv = derive_iv(key_id_, sequence_number_);
    std::string encrypted;
    try {
      encrypted = crypto::aes_encrypt_cbc(
          std::string_view(reinterpret_cast<const char *>(opus.data()), opus.size()),
          std::string_view(reinterpret_cast<const char *>(key_.data()), key_.size()),
          std::string_view(reinterpret_cast<const char *>(iv.data()), iv.size()),
          /*padding=*/true);
    } catch (const std::exception &error) {
      // Wolf dropped the packet without spending its sequence number, and logged the
      // first failure only. Its element could also fail here on an IV that was not a
      // number; ours is a uint32, so only an OpenSSL failure gets here. Never log the
      // key or the IV.
      if (!encryption_failed_) {
        encryption_failed_ = true;
        logs::log(logs::warning, "unable to encrypt audio packet, dropping audio: {}", error.what());
      }
      return packets;
    }
    packet.resize(sizeof(AudioRtpHeaders) + encrypted.size());
    copy_bytes(encrypted.data(), encrypted.size(), packet.data() + sizeof(AudioRtpHeaders));
  } else {
    packet.resize(sizeof(AudioRtpHeaders) + opus.size());
    copy_bytes(opus.data(), opus.size(), packet.data() + sizeof(AudioRtpHeaders));
  }

  auto &headers = headers_of_audio(packet);
  headers.rtp.header = 0x80;
  headers.rtp.packetType = kAudioOpusPayloadType;
  headers.rtp.sequenceNumber = boost::endian::native_to_big(sequence_number_);
  // Wolf multiplied the sequence number by the packet duration for the timestamp.
  headers.rtp.timestamp = boost::endian::native_to_big(static_cast<uint32_t>(sequence_number_) *
                                                       static_cast<uint32_t>(packet_duration_ms_));
  headers.rtp.ssrc = 0;

  // Wolf copied the whole packet into the block's shard for the FEC encoder.
  const auto blk_index = static_cast<std::size_t>(sequence_number_ % kAudioDataShards);
  const bool shard_fits = packet.size() <= static_cast<std::size_t>(kAudioMaxBlockSize);
  if (shard_fits) {
    std::memcpy(shards_[blk_index].data(), packet.data(), packet.size());
    shard_stored_[blk_index] = true;
  } else {
    logs::log(logs::warning,
              "audio packet is {} bytes, more than the {} byte FEC block; sending the block without parity",
              packet.size(),
              kAudioMaxBlockSize);
  }

  packets.push_back(std::move(packet));

  if (time_to_fec) {
    const bool block_complete = std::all_of(shard_stored_.begin(), shard_stored_.end(), [](bool stored) { return stored; });
    if (shard_fits && block_complete) {
      // Wolf took the block size from the packet that closed the block, and assumed
      // every packet in the block is the same size (Moonlight's Opus frames are).
      const auto block_size = packets.front().size();
      const auto payload_size = block_size - static_cast<std::size_t>(kRtpHeaderSize);
      if (moonlight::fec::encode(rs_.get(), shard_ptrs_.data(), kAudioTotalShards, static_cast<int>(block_size)) != 0) {
        logs::log(logs::warning, "error during audio FEC encoding");
      }

      for (std::uint8_t fec_index = 0; fec_index < kAudioFecShards; ++fec_index) {
        // Wolf built the FEC header in its own buffer and copied the payload from the
        // parity shard's RTP header offset on, so the first 12 bytes of the parity
        // shard are never sent (Moonlight's client does not need them: Reed-Solomon
        // reconstructs each byte position on its own).
        const auto &shard = shards_[static_cast<std::size_t>(kAudioDataShards + fec_index)];
        Packet fec_packet(sizeof(AudioFecPacket) + payload_size);
        auto &fec_headers = *reinterpret_cast<AudioFecPacket *>(fec_packet.data());
        fec_headers.rtp.header = 0x80;
        fec_headers.rtp.packetType = kAudioFecPayloadType;
        fec_headers.rtp.sequenceNumber =
            boost::endian::native_to_big(static_cast<uint16_t>(sequence_number_ + fec_index));
        fec_headers.rtp.timestamp = 0;
        fec_headers.rtp.ssrc = 0;
        fec_headers.fec_header.fec_shard_index = fec_index;
        fec_headers.fec_header.payload_type = kAudioOpusPayloadType;
        const auto base_sequence = static_cast<uint16_t>(sequence_number_ - (kAudioDataShards - 1));
        fec_headers.fec_header.base_sequence_number = boost::endian::native_to_big(base_sequence);
        fec_headers.fec_header.base_timestamp = boost::endian::native_to_big(static_cast<uint32_t>(base_sequence) *
                                                                            static_cast<uint32_t>(packet_duration_ms_));
        fec_headers.fec_header.ssrc = 0;

        std::memcpy(fec_packet.data() + sizeof(AudioFecPacket), shard.data() + kRtpHeaderSize, payload_size);
        packets.push_back(std::move(fec_packet));
      }
    }
    // Whether or not the block was encoded, the next block starts empty.
    shard_stored_.fill(false);
  }

  ++sequence_number_;
  return packets;
}

} // namespace couchdogs
