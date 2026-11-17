// Couchdogs' "On the TV" marker (M6c): the pill a device sees while its stream
// shows the TV's picture, drawn into that device's frames and nobody else's.
//
// Ours, not copied: Wolf drew nothing into a stream. The owner's design (ADR
// 0027's join, mockup approved) is a pill with the TV glyph and the words "On
// the TV" for five seconds after the device's stream switches to the TV, then
// the glyph alone while the device keeps watching, nothing once it goes back to
// its own screen. The TV's own screen stays clean: this is blended into the
// frames of the guest's stream after the capture handed them over, never into
// the screen's picture.
//
// The art is baked into the binary from brand/on-tv-*.png (drawn at a 1080p
// frame height, see brand/make_marker.py) and scaled to the frame here.

#pragma once

#include <chrono>
#include <cstdint>
#include <mutex>
#include <span>
#include <vector>

namespace couchdogs {

/// The height the marker's art is drawn for. Every other frame height scales it,
/// so the marker keeps the same share of the picture (720p gets two thirds).
inline constexpr int kMarkerArtHeight = 1080;

/// How long after a device switched to the TV the pill keeps its words. Long
/// enough to read from the couch, short enough not to sit on the TV's picture.
inline constexpr std::chrono::milliseconds kMarkerWords{5000};

/// How far the pill sits from the frame's top left corner at kMarkerArtHeight.
inline constexpr int kMarkerMargin = 12;

/// One image in memory: 8-bit BGRA with straight (not premultiplied) alpha, the
/// layout the PNGs decode to and the frames carry. `stride` is bytes per row.
struct MarkerImage {
  int width = 0;
  int height = 0;
  int stride = 0;
  std::vector<std::uint8_t> pixels;

  bool empty() const { return width <= 0 || height <= 0; }
  const std::uint8_t *row(int y) const {
    return pixels.data() + static_cast<std::ptrdiff_t>(y) * stride;
  }
};

/// A PNG as straight-alpha BGRA, through libavcodec's PNG decoder (the server
/// already links libav). Throws std::runtime_error when it is not a PNG this
/// build's decoder can read or when it is not RGBA.
MarkerImage decode_png_bgra(std::span<const std::uint8_t> png);

/// `image` scaled to width x height, bilinear. The alpha is averaged
/// premultiplied and divided back out, so a soft edge does not pick up the
/// transparent pixels' colour as a dark fringe.
MarkerImage scale_image(const MarkerImage &image, int width, int height);

/// Blends `image` onto a frame's pixels at (x, y), source-over, clipping to the
/// frame. `pixels` is BGRx or BGRA of `width` x `height` with `stride` bytes per
/// row (which may include padding). The frame's fourth byte is left alone: in
/// BGRx it is not a colour, and in BGRA the capture's alpha is not ours to
/// claim. Throws std::invalid_argument when `pixels` is smaller than the frame.
void blend_bgra(std::span<std::uint8_t> pixels, int stride, int width, int height,
                const MarkerImage &image, int x, int y);

/// What the marker shows. `pill` is the words, `glyph` the mark alone.
enum class MarkerState { none, pill, glyph };

/// The state for a device that is (`on_tv`) or is not showing the TV, and how
/// long ago its stream switched to it, with `words` as the time the pill keeps
/// its words. Pure, so the timing is tested without a clock or a wait.
MarkerState marker_state(bool on_tv, std::chrono::milliseconds since_switch,
                         std::chrono::milliseconds words = kMarkerWords);

/// The art as decoded from the baked PNGs: the words at 1080p and the glyph.
struct MarkerArt {
  MarkerImage pill;
  MarkerImage glyph;
};

/// Decodes and caches the baked art (brand/on-tv-pill.png, on-tv-glyph.png) once
/// for the process; throws std::runtime_error when the baked bytes do not decode.
/// Thread-safe.
const MarkerArt &marker_art();

/// Blends the marker into a stream's frames, scaling the art to the frame's
/// height and remembering the scaled copy (a screen keeps its size for hours, a
/// stream only rescales when it changes).
///
/// One thread uses a Marker at a time: each stream has its own.
class Marker {
public:
  explicit Marker(const MarkerArt &art) : art_(art) {}

  /// The art for `state` as tall as a frame of `frame_height`, or nullptr for
  /// MarkerState::none. Valid until the next call with another height.
  const MarkerImage *art_for(MarkerState state, int frame_height);

  /// Blends `state`'s art into a frame's pixels at the mockup's margin from the
  /// top left corner, scaled to the frame. Nothing for MarkerState::none.
  void draw(std::span<std::uint8_t> pixels, int width, int height, int stride, MarkerState state);

private:
  const MarkerArt &art_;
  struct Scaled {
    int height = 0;
    MarkerImage image;
  };
  Scaled pill_;
  Scaled glyph_;
};

} // namespace couchdogs
