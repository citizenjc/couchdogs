// Couchdogs' "On the TV" marker (M6c). See marker.hpp for what it is and why the
// server draws it into one device's stream.
//
// Ours, not copied: no upstream project has this marker. The PNGs are drawn by
// brand/make_marker.py and baked into the binary at configure time, so the
// runtime image needs no asset files, the same way the app icon is.

#include <marker.hpp>

#include <algorithm>
#include <array>
#include <cmath>
#include <cstring>
#include <format>
#include <stdexcept>
#include <string>
#include <utility>

// The baked art (see CMakeLists.txt's make_includable).
#include <brand/leave-frames.include.hpp>
#include <brand/marker-badge.include.hpp>
#include <brand/marker-menu-badge.include.hpp>
#include <brand/marker-menu-words.include.hpp>
#include <brand/marker-on-screen.include.hpp>
#include <brand/marker-on-tv.include.hpp>
#include <brand/pointer.include.hpp>

// FFmpeg's public headers are C: they carry no extern "C" guards.
extern "C" {
#include <libavcodec/avcodec.h>
#include <libavutil/error.h>
#include <libavutil/frame.h>
#include <libavutil/pixdesc.h>
#include <libavutil/pixfmt.h>
}

namespace couchdogs {
namespace {

/// One decoder context and its frame, freed however we leave.
struct Decoder {
  AVCodecContext *context = nullptr;
  AVPacket *packet = nullptr;
  AVFrame *frame = nullptr;

  ~Decoder() {
    av_frame_free(&frame);
    av_packet_free(&packet);
    avcodec_free_context(&context);
  }
};

/// libav's message for `error`, for an exception a reader can act on.
std::string av_error(int error) {
  std::array<char, AV_ERROR_MAX_STRING_SIZE> text{};
  av_strerror(error, text.data(), text.size());
  return text.data();
}

/// libav's name for a pixel format value, for an exception that says what the
/// decoder actually produced.
std::string pix_fmt_name(int format) {
  const auto *name = av_get_pix_fmt_name(static_cast<AVPixelFormat>(format));
  return name != nullptr ? name : std::format("unknown format {}", format);
}

/// One straight-alpha BGRA pixel from a decoded frame, whatever byte order the
/// decoder chose. The PNGs here are 8-bit RGBA, which libavcodec reports as
/// AV_PIX_FMT_RGBA; BGRA is accepted too since some builds hand that back.
/// `frame` is asked for its format, so a caller checks the format once.
void read_pixel(const AVFrame *frame, const std::uint8_t *from, std::uint8_t *to) {
  switch (static_cast<AVPixelFormat>(frame->format)) {
  case AV_PIX_FMT_RGBA:
    to[0] = from[2]; // B
    to[1] = from[1]; // G
    to[2] = from[0]; // R
    to[3] = from[3]; // A
    return;
  case AV_PIX_FMT_BGRA:
    std::memcpy(to, from, 4);
    return;
  default:
    throw std::runtime_error(std::format("the marker PNG decoded to {}, not RGBA", pix_fmt_name(frame->format)));
  }
}

bool same_format(const AVFrame *frame) {
  return frame->format == AV_PIX_FMT_RGBA || frame->format == AV_PIX_FMT_BGRA;
}

} // namespace

MarkerImage decode_png_bgra(std::span<const std::uint8_t> png) {
  const auto *codec = avcodec_find_decoder(AV_CODEC_ID_PNG);
  if (codec == nullptr) {
    throw std::runtime_error("this libavcodec has no PNG decoder, so the marker art cannot be read");
  }
  Decoder decoder;
  decoder.context = avcodec_alloc_context3(codec);
  if (decoder.context == nullptr) {
    throw std::runtime_error("cannot allocate the marker PNG's decoder");
  }
  if (const auto error = avcodec_open2(decoder.context, codec, nullptr); error < 0) {
    throw std::runtime_error(std::format("cannot open the marker PNG's decoder: {}", av_error(error)));
  }
  decoder.packet = av_packet_alloc();
  decoder.frame = av_frame_alloc();
  if (decoder.packet == nullptr || decoder.frame == nullptr) {
    throw std::runtime_error("cannot allocate the marker PNG's packet or frame");
  }
  // av_new_packet copies nothing and gives the packet a padded buffer, which the
  // decoder may read past the end of.
  if (const auto error = av_new_packet(decoder.packet, static_cast<int>(png.size())); error < 0) {
    throw std::runtime_error(std::format("cannot allocate the marker PNG's packet: {}", av_error(error)));
  }
  std::memcpy(decoder.packet->data, png.data(), png.size());
  if (const auto error = avcodec_send_packet(decoder.context, decoder.packet); error < 0) {
    throw std::runtime_error(std::format("the marker PNG was refused: {}", av_error(error)));
  }
  if (const auto error = avcodec_receive_frame(decoder.context, decoder.frame); error < 0) {
    throw std::runtime_error(std::format("the marker PNG did not decode: {}", av_error(error)));
  }
  if (!same_format(decoder.frame)) {
    throw std::runtime_error(
        std::format("the marker PNG decoded to {}, not RGBA", pix_fmt_name(decoder.frame->format)));
  }

  MarkerImage image;
  image.width = decoder.frame->width;
  image.height = decoder.frame->height;
  image.stride = image.width * 4;
  image.pixels.resize(static_cast<std::size_t>(image.stride) * static_cast<std::size_t>(image.height));
  for (int y = 0; y < image.height; ++y) {
    auto *out = image.pixels.data() + static_cast<std::ptrdiff_t>(y) * image.stride;
    const auto *in = decoder.frame->data[0] + static_cast<std::ptrdiff_t>(y) * decoder.frame->linesize[0];
    for (int x = 0; x < image.width; ++x) {
      read_pixel(decoder.frame, in + x * 4, out + x * 4);
    }
  }
  return image;
}

MarkerImage scale_image(const MarkerImage &image, int width, int height) {
  if (width <= 0 || height <= 0 || image.empty()) {
    throw std::invalid_argument("scale_image needs a size and an image");
  }
  MarkerImage out;
  out.width = width;
  out.height = height;
  out.stride = width * 4;
  out.pixels.resize(static_cast<std::size_t>(out.stride) * static_cast<std::size_t>(height));
  const double scale_x = static_cast<double>(image.width) / width;
  const double scale_y = static_cast<double>(image.height) / height;
  for (int y = 0; y < height; ++y) {
    // Pixel centres, so an edge pixel of the scale is the edge pixel of the art
    // rather than a blend with the nothing outside it.
    const double fy = std::clamp((y + 0.5) * scale_y - 0.5, 0.0, static_cast<double>(image.height - 1));
    const auto y0 = static_cast<int>(fy);
    const auto y1 = std::min(y0 + 1, image.height - 1);
    const double wy = fy - y0;
    auto *dst = out.pixels.data() + static_cast<std::ptrdiff_t>(y) * out.stride;
    for (int x = 0; x < width; ++x, dst += 4) {
      const double fx = std::clamp((x + 0.5) * scale_x - 0.5, 0.0, static_cast<double>(image.width - 1));
      const auto x0 = static_cast<int>(fx);
      const auto x1 = std::min(x0 + 1, image.width - 1);
      const double wx = fx - x0;

      // Each sample is premultiplied before it is averaged: an average of
      // straight colours would pull the pill's edge towards the black of the
      // transparent pixels and leave a dark fringe.
      const int rows[2] = {y0, y1};
      const double row_weights[2] = {1.0 - wy, wy};
      const int columns[2] = {x0, x1};
      const double column_weights[2] = {1.0 - wx, wx};
      double premultiplied[3]{};
      double alpha = 0;
      for (int r = 0; r < 2; ++r) {
        for (int c = 0; c < 2; ++c) {
          const auto *src = image.row(rows[r]) + columns[c] * 4;
          const double weight = row_weights[r] * column_weights[c];
          const double a = src[3] / 255.0;
          for (int channel = 0; channel < 3; ++channel) {
            premultiplied[channel] += weight * a * src[channel];
          }
          alpha += weight * a;
        }
      }
      if (alpha > 0) {
        for (int channel = 0; channel < 3; ++channel) {
          dst[channel] = static_cast<std::uint8_t>(std::clamp(std::lround(premultiplied[channel] / alpha), 0L, 255L));
        }
      }
      dst[3] = static_cast<std::uint8_t>(std::clamp(std::lround(alpha * 255.0), 0L, 255L));
    }
  }
  return out;
}

void blend_bgra(std::span<std::uint8_t> pixels, int stride, int width, int height,
                const MarkerImage &image, int x, int y, int opacity) {
  if (stride < width * 4 || pixels.size() < static_cast<std::size_t>(stride) * static_cast<std::size_t>(height)) {
    throw std::invalid_argument("blend_bgra needs a buffer of at least stride * height bytes");
  }
  opacity = std::clamp(opacity, 0, 255);
  if (opacity == 0) {
    return;
  }
  const int first_x = std::max(0, x);
  const int first_y = std::max(0, y);
  const int last_x = std::min(width, x + image.width);
  const int last_y = std::min(height, y + image.height);
  for (int row = first_y; row < last_y; ++row) {
    const auto *src = image.row(row - y) + (first_x - x) * 4;
    auto *dst = pixels.data() + static_cast<std::ptrdiff_t>(row) * stride + first_x * 4;
    for (int column = first_x; column < last_x; ++column, src += 4, dst += 4) {
      const unsigned alpha = opacity == 255 ? src[3] : (src[3] * static_cast<unsigned>(opacity) + 127) / 255;
      if (alpha == 0) {
        continue;
      }
      if (alpha == 255) {
        // The pill's border and words are opaque: no arithmetic, no rounding.
        std::memcpy(dst, src, 3);
        continue;
      }
      const unsigned rest = 255 - alpha;
      for (int channel = 0; channel < 3; ++channel) {
        dst[channel] = static_cast<std::uint8_t>((src[channel] * alpha + dst[channel] * rest + 127) / 255);
      }
      // dst[3] stays as it was: BGRx's X is not a colour, and a BGRA capture's
      // alpha is the screen's, not the marker's.
    }
  }
}

MarkerState marker_state(bool joined, bool on_tv, std::chrono::milliseconds since_switch,
                         std::chrono::milliseconds words, bool menu) {
  if (menu) {
    // A touch-only device's own screen (ADR 0048): "Menu" first, then the bars.
    return since_switch < words ? MarkerState::menu_words : MarkerState::menu_badge;
  }
  if (!joined) {
    return MarkerState::none;
  }
  if (since_switch < words) {
    return on_tv ? MarkerState::on_tv : MarkerState::on_screen;
  }
  return MarkerState::badge;
}

int marker_fade_step(std::chrono::milliseconds since_switch, std::chrono::milliseconds words,
                     std::chrono::milliseconds fade, int steps) {
  if (steps <= 0 || fade.count() <= 0 || words.count() <= 0) {
    return -1;
  }
  // Words shorter than the fade fade for all of their time.
  const auto start = std::max(std::chrono::milliseconds{0}, words - fade);
  if (since_switch < start || since_switch >= words) {
    return -1;
  }
  const auto step = static_cast<int>((since_switch - start).count() * steps / (words - start).count());
  return std::clamp(step, 0, steps - 1);
}

int leave_frame(std::chrono::milliseconds elapsed, std::chrono::milliseconds duration, int frames) {
  if (frames <= 0) {
    return 0;
  }
  if (elapsed.count() <= 0 || duration.count() <= 0) {
    return 0;
  }
  if (elapsed >= duration) {
    return frames - 1;
  }
  // The frame that matches the elapsed share, never past the last one.
  const auto frame = static_cast<int>(static_cast<double>(elapsed.count()) * frames / duration.count());
  return std::clamp(frame, 0, frames - 1);
}

int marker_dim_opacity(std::chrono::milliseconds since_ring, std::chrono::milliseconds after,
                       std::chrono::milliseconds fade, int steps) {
  if (since_ring < after) {
    return 255;
  }
  if (steps <= 0 || fade.count() <= 0) {
    return kMarkerDimOpacity;
  }
  const auto into = since_ring - after;
  if (into >= fade) {
    return kMarkerDimOpacity;
  }
  // The same shares as the crossfade (steps + 1 parts), so the ring is one step
  // further down each time and the resting opacity is the frame after the last
  // step. Only the steps change, so the stream re-marks a still picture a few
  // times and then not at all.
  const auto step = static_cast<int>(into.count() * steps / fade.count()) + 1;
  const auto share = static_cast<double>(step) / (steps + 1);
  return static_cast<int>(
      std::lround(255.0 - (255.0 - kMarkerDimOpacity) * std::min(1.0, share)));
}

const MarkerArt &marker_art() {
  // Decoded once for the process: every stream that shows another screen blends
  // the same art, and a decode per launch would be wasted work.
  static const MarkerArt art = [] {
    MarkerArt made;
    made.on_tv = decode_png_bgra(std::span<const std::uint8_t>(kMarkerOnTvPng, kMarkerOnTvPngSize));
    made.on_screen =
        decode_png_bgra(std::span<const std::uint8_t>(kMarkerOnScreenPng, kMarkerOnScreenPngSize));
    made.badge = decode_png_bgra(std::span<const std::uint8_t>(kMarkerBadgePng, kMarkerBadgePngSize));
    made.menu_words =
        decode_png_bgra(std::span<const std::uint8_t>(kMarkerMenuWordsPng, kMarkerMenuWordsPngSize));
    made.menu_badge =
        decode_png_bgra(std::span<const std::uint8_t>(kMarkerMenuBadgePng, kMarkerMenuBadgePngSize));
    made.leave.reserve(kLeaveFrames);
    for (const auto &[bytes, size] : kLeavePngFrames) {
      made.leave.push_back(decode_png_bgra(std::span<const std::uint8_t>(bytes, size)));
    }
    made.pointer = decode_png_bgra(std::span<const std::uint8_t>(kPointerPng, kPointerPngSize));
    return made;
  }();
  return art;
}

const MarkerImage *Marker::art_for(MarkerState state, int frame_height) {
  if (state == MarkerState::none || frame_height <= 0) {
    return nullptr;
  }
  const MarkerImage &original = state == MarkerState::on_tv      ? art_.on_tv
                                : state == MarkerState::on_screen ? art_.on_screen
                                : state == MarkerState::menu_words ? art_.menu_words
                                : state == MarkerState::menu_badge ? art_.menu_badge
                                                                   : art_.badge;
  Scaled &scaled = state == MarkerState::on_tv        ? on_tv_
                   : state == MarkerState::on_screen  ? on_screen_
                   : state == MarkerState::menu_words ? menu_words_
                   : state == MarkerState::menu_badge ? menu_badge_
                                                      : badge_;
  if (scaled.height == frame_height) {
    return &scaled.image;
  }
  // The art is drawn for a 1080p frame, so a shorter frame gets it smaller (720p
  // is two thirds) and the pill keeps the same share of the picture.
  const auto scale = static_cast<double>(frame_height) / kMarkerArtHeight;
  const auto height = std::max(1, static_cast<int>(std::lround(original.height * scale)));
  const auto width = std::max(1, static_cast<int>(std::lround(original.width * scale)));
  scaled.image = scale_image(original, width, height);
  scaled.height = frame_height;
  return &scaled.image;
}

const MarkerImage *Marker::leave_for(int frame, int frame_height) {
  if (frame < 0 || frame_height <= 0 || art_.leave.empty()) {
    return nullptr;
  }
  const auto index = std::min(frame, static_cast<int>(art_.leave.size()) - 1);
  if (leave_.size() != art_.leave.size()) {
    leave_.resize(art_.leave.size());
  }
  auto &scaled = leave_[static_cast<std::size_t>(index)];
  if (scaled.height == frame_height) {
    return &scaled.image;
  }
  const auto &original = art_.leave[static_cast<std::size_t>(index)];
  const auto scale = static_cast<double>(frame_height) / kMarkerArtHeight;
  const auto height = std::max(1, static_cast<int>(std::lround(original.height * scale)));
  const auto width = std::max(1, static_cast<int>(std::lround(original.width * scale)));
  scaled.image = scale_image(original, width, height);
  scaled.height = frame_height;
  return &scaled.image;
}

void Marker::draw(std::span<std::uint8_t> pixels, int width, int height, int stride,
                  MarkerState state, int progress_frame, int fade_step, int opacity) {
  const auto *image = progress_frame >= 0 ? leave_for(progress_frame, height)
                                          : art_for(state, height);
  if (image == nullptr) {
    return;
  }
  opacity = std::clamp(opacity, 0, 255);
  // The resting ring is dimmed, and a crossfade at the same time would have to
  // scale its own two opacities as well, so every blend goes through here.
  const auto at = [opacity](int alpha) { return alpha * opacity / 255; };
  if (opacity == 0) {
    return;
  }
  const bool words = state == MarkerState::on_tv || state == MarkerState::on_screen ||
                     state == MarkerState::menu_words;
  if (progress_frame < 0 && words && fade_step >= 0) {
    // Step 0 is a little faded already and the last step a little short of
    // the badge alone, which is the frame after the fade.
    const double share = static_cast<double>(std::min(fade_step, kMarkerFadeSteps - 1) + 1) / (kMarkerFadeSteps + 1);
    const int badge = static_cast<int>(std::lround(255.0 * share));
    blend_bgra(pixels, stride, width, height, *image, 0, 0, at(255 - badge));
    // art_for keeps a copy per state, so the words' pointer stays valid. The
    // touch menu fades into its own badge, a join into the ring.
    const auto target = state == MarkerState::menu_words ? MarkerState::menu_badge : MarkerState::badge;
    if (const auto *ring = art_for(target, height)) {
      blend_bgra(pixels, stride, width, height, *ring, 0, 0, at(badge));
    }
    return;
  }
  blend_bgra(pixels, stride, width, height, *image, 0, 0, opacity);
}

void Marker::draw_pointer(std::span<std::uint8_t> pixels, int width, int height, int stride, int x, int y) {
  if (height <= 0 || art_.pointer.empty()) {
    return;
  }
  const auto scale = static_cast<double>(height) / kMarkerArtHeight;
  if (pointer_.height != height) {
    const auto &original = art_.pointer;
    pointer_.image = scale_image(original, std::max(1, static_cast<int>(std::lround(original.width * scale))),
                                 std::max(1, static_cast<int>(std::lround(original.height * scale))));
    pointer_.height = height;
  }
  const auto hotspot = static_cast<int>(std::lround(kPointerHotspot * scale));
  blend_bgra(pixels, stride, width, height, pointer_.image, x - hotspot, y - hotspot);
}

} // namespace couchdogs
