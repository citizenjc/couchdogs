// Couchdogs' encoders (M6a Task 7): the cases the brief names, plus the surround
// header the dispatch asks for.
//
// The video cases inspect a real AVCodecContext instead of opening a device, so
// they run anywhere: the options and the codec choice checked here are the ones
// VideoEncoder hands the same context on a machine with a GPU (the settings come
// from one pure function, see encoder.hpp). Opening the device and encoding a
// picture is what `selftest-encode` does on the host (Task 11). The audio cases
// need no device, so the Opus path is covered completely here.

#include <catch2/catch_test_macros.hpp>

#include <array>
#include <cstdint>
#include <string>
#include <string_view>
#include <vector>

// FFmpeg's public headers are C: they carry no extern "C" guards, so a C++
// translation unit has to wrap them or every symbol comes out mangled.
extern "C" {
#include <libavcodec/avcodec.h>
#include <libavutil/opt.h>
}

#include <capture.hpp>
#include <encoder.hpp>
#include <rtsp.hpp>

namespace {

/// The stream a 1080p60 Moonlight client asks for: HEVC, 20 Mbit/s, two slices,
/// full range BT.709, so every option the encoder takes is exercised.
couchdogs::StreamConfig hevc_1080p60() {
  couchdogs::StreamConfig config;
  config.codec = couchdogs::Codec::HEVC;
  config.width = 1920;
  config.height = 1080;
  config.fps = 60;
  config.bitrate_kbps = 20000;
  config.slices = 2;
  config.full_range = true;
  config.colorspace = 1; // BT.709
  return config;
}

/// A captured 1080p BGRx frame: the pixels are irrelevant here, only the size,
/// the stride and the DRM format are read by video_settings.
couchdogs::Frame bgrx_frame(int width, int height) {
  couchdogs::Frame frame;
  frame.width = width;
  frame.height = height;
  frame.stride = width * 4;
  frame.drm_format = couchdogs::kDrmFormatXrgb8888;
  return frame;
}

/// The frame's samples for one Opus frame: a moving tone, so the encoder has
/// something to code rather than silence.
std::vector<int16_t> tone(int channels, std::size_t frames, int step) {
  std::vector<int16_t> pcm(channels * frames);
  for (std::size_t i = 0; i < frames; ++i) {
    const auto value = static_cast<int16_t>(8000 * ((static_cast<int>(i) + step) % 48 < 24 ? 1 : -1));
    for (int channel = 0; channel < channels; ++channel) {
      pcm[i * static_cast<std::size_t>(channels) + static_cast<std::size_t>(channel)] = value;
    }
  }
  return pcm;
}

} // namespace

TEST_CASE("opus encodes 5 ms stereo to one packet") {
  couchdogs::OpusEncoder encoder(2);
  // 5 ms at 48 kHz is 240 samples per channel, which is one Opus frame.
  constexpr std::size_t kFrames = 240;

  std::vector<std::size_t> sizes;
  for (int packet = 0; packet < 8; ++packet) {
    const auto pcm = tone(2, kFrames, packet * 24);
    const auto encoded = encoder.encode(pcm);
    // Exactly one packet per frame, and never an empty one: Task 8 sends one
    // Opus packet per RTP payload.
    REQUIRE_FALSE(encoded.empty());
    sizes.push_back(encoded.size());
  }

  // CBR: every packet is the same size, which the audio FEC in Task 5 needs to
  // shard packets evenly.
  for (const auto size : sizes) {
    CHECK(size == sizes.front());
  }

  // A frame that is not one Opus frame long is a bug in the caller, not a
  // packet to pad: the capture hands over exactly 5 ms.
  REQUIRE_THROWS_AS(encoder.encode(std::vector<int16_t>(479)), std::invalid_argument);
}

TEST_CASE("opus surround header matches Moonlight's advertisement") {
  // The counts DESCRIBE advertises (rtsp.cpp kAudioConfigs, from Wolf's
  // AUDIO_CONFIGURATIONS at dfbcda0); a mismatch leaves a surround client with
  // the wrong number of Opus streams and no sound.
  struct Case {
    int channels;
    int streams;
    int coupled_streams;
  };
  constexpr std::array<Case, 3> kCases{{{2, 1, 1}, {6, 4, 2}, {8, 5, 3}}};

  for (const auto &expected : kCases) {
    INFO("channels: " << expected.channels);
    couchdogs::OpusEncoder encoder(expected.channels);
    const auto head = encoder.extradata();

    // OpusHead: magic, version, channels, pre-skip, rate, gain, mapping family,
    // then (family 1 only) stream count, coupled count and the mapping table.
    REQUIRE(head.size() >= 19);
    CHECK(std::string_view(reinterpret_cast<const char *>(head.data()), 8) == "OpusHead");
    CHECK(head[8] == 1); // version
    CHECK(head[9] == expected.channels);

    // libavcodec uses mapping family 0 for plain stereo, where the Opus spec
    // fixes one stream and one coupled stream, and family 1 above that. Either
    // way the stream counts are the ones Moonlight advertises.
    if (expected.channels == 2) {
      CHECK(head[18] == 0);
    } else {
      CHECK(head[18] == 1);
      REQUIRE(head.size() >= 21 + static_cast<std::size_t>(expected.channels));
      CHECK(head[19] == expected.streams);
      CHECK(head[20] == expected.coupled_streams);
    }
  }
}

TEST_CASE("video options for HEVC have no B-frames and infinite GOP") {
  const auto settings = couchdogs::video_settings(hevc_1080p60(), bgrx_frame(1920, 1080));
  CHECK(settings.encoder == "hevc_vaapi");

  // Apply them to a real context: this is exactly what VideoEncoder does before
  // avcodec_open2, so an option name or value libavcodec refuses fails here.
  const auto *codec = avcodec_find_encoder_by_name(settings.encoder.c_str());
  REQUIRE(codec != nullptr);
  AVCodecContext *context = avcodec_alloc_context3(codec);
  REQUIRE(context != nullptr);
  couchdogs::apply(settings, context);

  // No B-frames: they would add a frame of delay.
  CHECK(context->max_b_frames == 0);
  // Infinite GOP: a key frame interval far past any stream, so only a requested
  // force_idr starts a new one (periodic IDRs waste the client's bitrate). It is
  // INT16_MAX, not INT_MAX: libavcodec passes gop_size to the driver as
  // intra_period/intra_idr_period and Mesa overflows on a huge value there.
  CHECK(context->gop_size >= INT16_MAX);
  // Peak rate at the negotiated bitrate, with a VBV buffer of one frame's worth
  // for low latency.
  CHECK(context->bit_rate == 20000 * 1000);
  CHECK(context->rc_max_rate == 20000 * 1000);
  CHECK(context->rc_buffer_size == (20000 * 1000) / 60);
  CHECK(context->slices == 2);
  // The colour description Moonlight's client decodes with: full range BT.709
  // here, which is Wolf's jpeg + bt709 (streaming/streaming.cpp:79-92 at dfbcda0).
  CHECK(context->color_range == AVCOL_RANGE_JPEG);
  CHECK(context->colorspace == AVCOL_SPC_BT709);
  CHECK(context->color_primaries == AVCOL_PRI_BT709);
  CHECK(context->color_trc == AVCOL_TRC_BT709);

  // The VAAPI encoder's own options: a single frame in flight, VBR (ADR 0017),
  // and a key frame interval that never comes round.
  int64_t value = 0;
  REQUIRE(av_opt_get_int(context->priv_data, "async_depth", 0, &value) == 0);
  CHECK(value == 1);
  REQUIRE(av_opt_get_int(context->priv_data, "rc_mode", 0, &value) == 0);
  // libavcodec's VAAPI rc modes: 0 auto, 1 CQP, 2 CBR, 3 VBR. CBR stuck at
  // the quality of the last busy scene on a still screen (ADR 0017).
  CHECK(value == 3);
  REQUIRE(av_opt_get_int(context->priv_data, "idr_interval", 0, &value) == 0);
  CHECK(value >= 1'000'000); // 124 days of frames at 60 fps

  avcodec_free_context(&context);
}

TEST_CASE("H264 asked gives h264_vaapi") {
  auto config = hevc_1080p60();
  config.codec = couchdogs::Codec::H264;

  const auto settings = couchdogs::video_settings(config, bgrx_frame(1920, 1080));
  CHECK(settings.encoder == "h264_vaapi");
  // Present in the libavcodec the server links, so the name is not just a string.
  CHECK(avcodec_find_encoder_by_name(settings.encoder.c_str()) != nullptr);
}

TEST_CASE("the filter graph converts with the client's colour matrix and range") {
  // A BT.601 limited-range client: the video processor must convert to SMPTE 170M
  // in the limited range, not leave the driver's default while the VUI says 601.
  auto bt601 = hevc_1080p60();
  bt601.colorspace = 0;
  bt601.full_range = false;
  auto settings = couchdogs::video_settings(bt601, bgrx_frame(1920, 1080));
  CHECK(settings.filter.find("out_color_matrix=smpte170m") != std::string::npos);
  CHECK(settings.filter.find("out_range=limited") != std::string::npos);
  CHECK(settings.filter.find("out_color_primaries=smpte170m") != std::string::npos);
  CHECK(settings.filter.find("out_color_transfer=smpte170m") != std::string::npos);

  // A full-range BT.709 client: both the full-range conversion and the matrix the
  // encoder's VUI then signals.
  auto bt709 = hevc_1080p60();
  bt709.colorspace = 1;
  bt709.full_range = true;
  settings = couchdogs::video_settings(bt709, bgrx_frame(1920, 1080));
  CHECK(settings.filter.find("out_color_matrix=bt709") != std::string::npos);
  CHECK(settings.filter.find("out_range=full") != std::string::npos);
  CHECK(settings.filter.find("out_color_primaries=bt709") != std::string::npos);
  CHECK(settings.filter.find("out_color_transfer=bt709") != std::string::npos);
}

TEST_CASE("a refused slice count retries with one slice") {
  auto config = hevc_1080p60();
  config.slices = 4;
  const auto settings = couchdogs::video_settings(config, bgrx_frame(1920, 1080));

  // The retry keeps everything else and only lowers the slice count.
  const auto retry = couchdogs::retry_without_slices(settings);
  REQUIRE(retry.has_value());
  const auto *codec = avcodec_find_encoder_by_name(retry->encoder.c_str());
  REQUIRE(codec != nullptr);
  AVCodecContext *context = avcodec_alloc_context3(codec);
  REQUIRE(context != nullptr);
  couchdogs::apply(*retry, context);
  CHECK(context->slices == 1);
  CHECK(context->bit_rate == 20000 * 1000);
  CHECK(retry->filter == settings.filter);
  avcodec_free_context(&context);

  // One slice is the end of the line: a second failure is a real failure.
  CHECK_FALSE(couchdogs::retry_without_slices(*retry).has_value());
}

TEST_CASE("the filter graph converts the captured format at the stream size") {
  const auto config = hevc_1080p60();

  // The screen is 1440p and the client asked for 1080p: the graph converts and
  // scales, so the client never gets a size it did not ask for.
  const auto settings = couchdogs::video_settings(config, bgrx_frame(2560, 1440));
  CHECK(settings.buffer_args.find("video_size=2560x1440") != std::string::npos);
  CHECK(settings.buffer_args.find("pix_fmt=bgr0") != std::string::npos);
  CHECK(settings.filter.find("hwupload") != std::string::npos);
  CHECK(settings.filter.find("scale_vaapi=w=1920:h=1080:format=nv12") != std::string::npos);

  // ARGB8888 is the other format the capture offers; it carries alpha, so the
  // buffer must be told bgra, not bgr0.
  auto argb = bgrx_frame(1920, 1080);
  argb.drm_format = couchdogs::kDrmFormatArgb8888;
  CHECK(couchdogs::video_settings(config, argb).buffer_args.find("pix_fmt=bgra") != std::string::npos);

  // A format the capture never produces is a bug, not something to guess at.
  auto unknown = bgrx_frame(1920, 1080);
  unknown.drm_format = 0x34325230; // 'XR20', not one of the capture's two
  CHECK_THROWS_AS(couchdogs::video_settings(config, unknown), std::invalid_argument);
}
