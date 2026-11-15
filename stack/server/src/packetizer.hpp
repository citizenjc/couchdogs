// Couchdogs' Moonlight packetizer (M6a Task 5): the RTP packets a Moonlight
// client expects, built on plain buffers instead of GStreamer elements.
//
// Adapted from Wolf (games-on-whales/wolf, MIT) src/moonlight-server/gst-plugin/
// video.hpp, audio.hpp and utils.hpp at dfbcda0; changes: no GStreamer (Wolf's two
// GstBuffer elements became VideoPacketizer and AudioPacketizer over
// std::vector<uint8_t>), the state Wolf kept in element fields is constructor
// arguments, and two arguments are new because Wolf's bytes depend on values its
// own entry points took from the element: `add_padding` for video and the packet
// duration for audio. The audio element's FEC shard buffers are zeroed instead of
// left uninitialised, a packet too large for them skips FEC instead of overflowing
// them, a payload size Wolf would have divided by zero is refused, and the video
// sequence number advances with every frame even when FEC is off (Wolf repeated the
// previous frame's numbers, which a client's packet tracking cannot use). Apart from
// that counter, the wire bytes are Wolf's, field for field.

#pragma once

#include <array>
#include <cstddef>
#include <cstdint>
#include <span>
#include <vector>

#include <moonlight/data-structures.hpp>
#include <moonlight/fec.hpp>

namespace couchdogs {

/// One RTP packet, ready to send: Wolf's GstBuffer without the buffer object.
using Packet = std::vector<uint8_t>;

// Wolf's constants (src/moonlight-protocol/moonlight/data-structures.hpp and
// src/moonlight-server/gst-plugin/gstrtpmoonlightpay_audio.hpp at dfbcda0).
inline constexpr uint8_t kFlagExtension = 0x10;
inline constexpr uint8_t kFlagContainsPicData = 0x01;
inline constexpr uint8_t kFlagEof = 0x02;
inline constexpr uint8_t kFlagSof = 0x04;
/// The RTP header length Moonlight subtracts from the negotiated packet size.
inline constexpr int kMaxRtpHeaderSize = 16;
/// DATA_SHARDS_MAX: the most Reed-Solomon shards nanors encodes in one block.
inline constexpr int kVideoShardsMax = 255;
inline constexpr int kAudioDataShards = 4;
inline constexpr int kAudioFecShards = 2;
inline constexpr int kAudioTotalShards = kAudioDataShards + kAudioFecShards;
/// AUDIO_MAX_BLOCK_SIZE: Wolf sized its audio shard buffers at this.
inline constexpr int kAudioMaxBlockSize = 1400;
inline constexpr uint8_t kAudioOpusPayloadType = 97;
inline constexpr uint8_t kAudioFecPayloadType = 127;
/// Wolf replaces nanors' Reed-Solomon parity matrix with OpenFEC's for audio: the
/// two disagree for 4 data shards, and only OpenFEC's matches what Nvidia's
/// client computes. (Wolf's comment, kept because the bytes are what matter.)
inline constexpr std::array<uint8_t, 8> kAudioFecParity = {0x77, 0x40, 0x38, 0x0e, 0xc7, 0xa7, 0x0d, 0x6c};

// The packet layouts below are the wire format: Wolf cast GstBuffer memory to
// these structs, so they are packed and their sizes are asserted. Fields keep
// Wolf's names and the vendored moonlight:: structures' field names.

#pragma pack(push, 1)

/// Every video packet starts with the RTP header, four reserved bytes, then the
/// NV_VIDEO_PACKET Moonlight reads its FEC information from.
struct VideoRtpHeaders {
  moonlight::RTP_PACKET rtp;
  char reserved[4];
  moonlight::NV_VIDEO_PACKET packet;
};

/// The codec-independent header a video payload starts with.
struct VideoShortHeader {
  /// Always 0x01.
  uint8_t header_type;
  uint8_t unknown[2];
  /// 1 normal P-frame, 2 IDR frame. Wolf also defines 4 and 5 and never sends them.
  uint8_t frame_type;
  /// Payload length of the final packet, little endian (Sunshine's extension for
  /// codecs that cannot take zero padding, such as AV1).
  uint16_t last_payload_len;
  uint8_t unknown2[2];
};

struct AudioRtpHeaders {
  moonlight::RTP_PACKET rtp;
};

struct AudioFecHeader {
  uint8_t fec_shard_index;
  uint8_t payload_type;
  uint16_t base_sequence_number;
  uint32_t base_timestamp;
  uint32_t ssrc;
};

/// The FEC packets' RTP header and their own header. Wolf writes both into the
/// parity shard before copying the payload out of it, so the payload starts with a
/// copy of this header; that is the byte layout Moonlight's client reads.
struct AudioFecPacket {
  moonlight::RTP_PACKET rtp;
  AudioFecHeader fec_header;
};

#pragma pack(pop)

static_assert(sizeof(VideoRtpHeaders) == 32, "the on-wire video header is 32 bytes");
static_assert(sizeof(VideoShortHeader) == 8, "the on-wire short header is 8 bytes");
static_assert(sizeof(AudioRtpHeaders) == 12, "an RTP header is 12 bytes");
static_assert(sizeof(AudioFecPacket) == 24, "the on-wire audio FEC header is 24 bytes");

/// Moonlight's IV: the client's key id (the win32 `rikeyid` of SETUP) plus the
/// stream's packet counter in big endian, zero padded to AES' block size.
/// Ported from Wolf's derive_iv (gst-plugin/utils.hpp), which took the key id as a
/// decimal string parsed with std::stoul; here it is already a number.
std::array<uint8_t, 16> derive_iv(uint32_t key_id, uint32_t sequence);

/// Splits an encoded video frame into Moonlight's RTP packets: an 8-byte short
/// header, the frame split over payloads of `payload_size - kMaxRtpHeaderSize`
/// bytes, Reed-Solomon parity packets when FEC is on, and the sequence and frame
/// counters Wolf kept in its element.
///
/// Wolf's `payload_size` property is what the client negotiated (Moonlight sends
/// 1392 or 1024), `fec_percentage` Moonlight's 20 (0 turns FEC off), and
/// `min_fec_packets` Moonlight's minimum parity count (2). `add_padding` pads the
/// final packet up to a full payload: Wolf's element defaulted it to true and its
/// streaming pipeline never changed it, but its tests set it to false, so it is an
/// argument here. Throws std::invalid_argument for a packet size Wolf would have
/// divided by zero (16 or less).
///
/// One further deviation: the sequence number advances with every frame, including
/// with FEC off. Wolf advanced it only inside its FEC branches, so a FEC-off frame of
/// its repeated the previous frame's numbers (its RTSP layer always asked for 20%, so
/// its own server never took that path). Ours repeats a number only after 65536
/// packets, because a client tracks packets by it and the stream layer reads
/// sequence_number() for the next frame.
class VideoPacketizer {
public:
  VideoPacketizer(int payload_size, int fec_percentage, int min_fec_packets, bool add_padding = true);

  /// One call per encoded frame. `idr` is Wolf's "not a delta unit": it picks frame
  /// type 2 (IDR) over 1 (P-frame).
  std::vector<Packet> packetize(std::span<const uint8_t> frame, bool idr);

  /// The next RTP sequence number. Wolf's element counted a uint32 and truncated
  /// the wire field to 16 bits, so this grows past 65535.
  uint32_t sequence_number() const noexcept { return sequence_number_; }
  /// The frame index sent in every packet of the last frame.
  uint32_t frame_number() const noexcept { return frame_number_; }

private:
  /// One Reed-Solomon block over data packets [first, last), Wolf's
  /// generate_fec_packets: rewrites those packets' FEC fields and leaves the parity
  /// packets in parity_. `last_block_index` is Wolf's marker for a frame that was
  /// split into three blocks (0 when it was not).
  void encode_fec_block(std::vector<Packet> &packets,
                        int first,
                        int last,
                        int block_index,
                        int last_block_index,
                        uint32_t sequence_base);

  int payload_size_;
  int fec_percentage_;
  int min_fec_packets_;
  bool add_padding_;

  uint32_t sequence_number_ = 0;
  uint32_t frame_number_ = 0;

  /// The block's data and parity shards laid out contiguously for nanors, and the
  /// parity packets built from it. Members so a frame allocates them once.
  std::vector<uint8_t> shards_;
  std::vector<Packet> parity_;
};

/// Turns encoded Opus packets into Moonlight's RTP packets, protected with
/// Reed-Solomon parity every fourth packet, optionally AES-128-CBC encrypted.
///
/// `key` is the 16-byte AES key of the stream (Moonlight's `rikey`) and `key_id`
/// its 32-bit id (`rikeyid`); Wolf took the same two from the element as a hex
/// string and a decimal string. `packet_duration_ms` is Wolf's `packet_duration`
/// property, 5 for Moonlight's Opus frames: it goes into every timestamp.
class AudioPacketizer {
public:
  AudioPacketizer(bool encrypt, std::array<uint8_t, 16> key, uint32_t key_id, int packet_duration_ms = 5);

  /// One call per Opus packet: the data packet, plus two FEC packets every fourth
  /// call. Empty when encryption fails, which is Wolf's "drop the packet and do not
  /// spend its sequence number".
  std::vector<Packet> packetize(std::span<const uint8_t> opus);

  /// The next RTP sequence number (uint16 in Wolf's element, so it wraps at 65535).
  uint16_t sequence_number() const noexcept { return sequence_number_; }
  /// Whether an encryption error has been logged already (Wolf logged one, not one
  /// per packet).
  bool encryption_failed() const noexcept { return encryption_failed_; }

private:
  bool encrypt_;
  std::array<uint8_t, 16> key_;
  uint32_t key_id_;
  int packet_duration_ms_;

  uint16_t sequence_number_ = 0;
  bool encryption_failed_ = false;

  /// The last four data packets (header and payload) and the two parity shards
  /// nanors writes, all kAudioMaxBlockSize bytes. Wolf allocated the same six
  /// buffers uninitialised; zeroing them makes the bytes a repeated input produces
  /// reproducible (Wolf assumed all audio packets in a block are the same size, so
  /// nothing beyond the current block size should ever be read).
  std::array<std::array<uint8_t, kAudioMaxBlockSize>, kAudioTotalShards> shards_{};
  std::array<uint8_t *, kAudioTotalShards> shard_ptrs_{};
  /// The four data shards of the block being filled. A packet too large for a shard
  /// is not stored here (Wolf's copy would have run past its buffer), and a block
  /// with a gap is sent without parity instead of encoded from stale bytes.
  std::array<bool, kAudioDataShards> shard_stored_{};
  /// nanors with Wolf's OpenFEC parity matrix for audio.
  moonlight::fec::rs_ptr rs_;
};

} // namespace couchdogs
