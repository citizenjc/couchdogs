// Couchdogs' status pill, drawn into a device's stream (ADR 0033). It marks a
// stream that shows a screen the device joined, with the pill's two states:
//
//   badge       the join ring alone while the device keeps watching another
//               screen: the ring means "joined" everywhere in Couchdogs
//   progress    a hold filling up: the ring grows into "Leave" and its meter
//               fills. The frames are baked by the art module (kLeaveFrames);
//               the stream picks the one matching the hold's elapsed time, so
//               the animation is the drawer's own and no message drives it.
//
// The ring waits kMarkerQuiet after a switch, then fades in: the screen the
// device joined shows its own "<device> joined" toast in that time (the runner
// sends it on every join), and the joining device sees that toast in its
// stream. Words of the stream's own on top of it were two pills saying one thing
// (owner, 2026-11-20). The ring sits where every pill sits, top left at the
// 12 px margin (1080p); a later toast on the joined screen shows under it.
//
// Ours, not copied: Wolf drew nothing into a stream. Only the guest's stream is
// marked: nothing is ever drawn on a screen's own picture, and a stream on its
// own screen passes its frames through untouched.
//
// The art is baked into the binary from brand/*.png (drawn at a 1080p frame
// height, see brand/make_marker.py) and scaled to the frame here.

#pragma once

#include <chrono>
#include <cstdint>
#include <mutex>
#include <span>
#include <vector>

namespace couchdogs {

/// The height the art is drawn for. Every other frame height scales it, so the
/// pill keeps the same share of the picture (720p gets two thirds). Same number
/// as pill.ART_HEIGHT in stack/images/screen/pill.py; a Python test checks it.
inline constexpr int kMarkerArtHeight = 1080;

/// How long after a device switched screens the ring stays away: the joined
/// screen's toast (the runner's TOAST_SECONDS, 4 s) is the announcement, and the
/// ring fades in after it. Long enough for the toast, short enough that the
/// joined state shows soon.
inline constexpr std::chrono::milliseconds kMarkerQuiet{5000};

/// How long the ring takes to fade in, ending where the quiet time ends, and in
/// how many steps. Each step is one more blended copy of the picture, so a still
/// screen is re-marked only per step, never per frame. pill.FADE_MS and
/// pill.FADE_STEPS in the art module; the TV's viewer uses the same pair.
inline constexpr std::chrono::milliseconds kMarkerFade{320};
inline constexpr int kMarkerFadeSteps = 8;

/// How far the ring sits from the frame's top left corner at kMarkerArtHeight,
/// both ways: the top edge, like every other pill. pill.MARGIN in the art module.
inline constexpr int kMarkerMargin = 12;

/// How many baked frames one progress state has (pill.PROGRESS_STEPS). The
/// stream picks one by the hold's elapsed time; a Python test checks the count.
inline constexpr int kLeaveFrames = 30;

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
/// `opacity` (0 to 255) scales the art's own alpha: the ring's fade-in draws it
/// at partial opacity.
void blend_bgra(std::span<std::uint8_t> pixels, int stride, int width, int height,
                const MarkerImage &image, int x, int y, int opacity = 255);

/// What the stream shows of the pill, without a hold. `progress` is separate:
/// it comes from the hold the stream was told about, not from the screen.
enum class MarkerState { none, badge };

/// The state for a stream: `joined` says whether it shows a screen the device
/// joined, `since_switch` how long ago it switched, `quiet` the time the joined
/// screen's toast has to itself. Not joined, or joined within the quiet time
/// before the fade, is `none`; after that `badge`. Pure, so the timing is tested
/// without a clock or a wait.
MarkerState marker_state(bool joined, std::chrono::milliseconds since_switch,
                         std::chrono::milliseconds quiet = kMarkerQuiet,
                         std::chrono::milliseconds fade = kMarkerFade);

/// The step of the ring's fade-in, `since_switch` after the switch: -1 outside
/// it (nothing before, the ring alone after), else 0 (just begun) to steps - 1.
/// It ends where the quiet time ends, so the ring alone is the fade's next
/// frame. Pure, like marker_state.
int marker_fade_step(std::chrono::milliseconds since_switch,
                     std::chrono::milliseconds quiet = kMarkerQuiet,
                     std::chrono::milliseconds fade = kMarkerFade, int steps = kMarkerFadeSteps);

/// The progress frame for a hold `elapsed` into `duration`: 0 is the badge it
/// grows from, kLeaveFrames - 1 the full pill. Clamped, so a late or early call
/// still lands on a frame. Negative elapsed or duration gives the badge.
int leave_frame(std::chrono::milliseconds elapsed, std::chrono::milliseconds duration,
                int frames = kLeaveFrames);

/// How long the mouse pointer stays on a device's stream after its last move,
/// click or scroll (ADR 0028). Shorter than Gamescope's own 10 s: a pointer left
/// over a video is in the way, and the next move brings it back at once.
inline constexpr std::chrono::milliseconds kPointerIdle{3000};

/// Where the pointer art's tip is, in its 1080p pixels: make_marker.py draws the
/// arrow's tip POINTER_OUTLINE in from the top left, and the tip is what sits on
/// the pointer's position.
inline constexpr int kPointerHotspot = 2;

/// The art as decoded from the baked PNGs: the badge, the progress frames and
/// the mouse pointer.
struct MarkerArt {
  MarkerImage badge;
  std::vector<MarkerImage> leave;
  MarkerImage pointer;
};

/// Decodes and caches the baked art (brand/join-badge.png, leave-*.png,
/// pointer.png) once for the process; throws std::runtime_error
/// when the baked bytes do not decode. Thread-safe.
const MarkerArt &marker_art();

/// Blends the pill into a stream's frames, scaling the art to the frame's height
/// and remembering the scaled copies (a screen keeps its size for hours, a
/// stream only rescales when it changes).
///
/// One thread uses a Marker at a time: each stream has its own.
class Marker {
public:
  explicit Marker(const MarkerArt &art) : art_(art) {}

  /// The art for `state` as tall as a frame of `frame_height`, or nullptr for
  /// MarkerState::none. Valid until the next call with another height.
  const MarkerImage *art_for(MarkerState state, int frame_height);

  /// The progress frame `frame` as tall as a frame of `frame_height`, or
  /// nullptr when there is no art. Valid until the next call with another
  /// height or frame.
  const MarkerImage *leave_for(int frame, int frame_height);

  /// Blends `state`'s art into a frame's pixels at the margin from the top left
  /// corner, scaled to the frame. `progress_frame` is -1 for no hold, else a
  /// frame index: a hold replaces the state's art with the growing pill.
  /// `fade_step` (marker_fade_step) draws the badge part way faded in.
  void draw(std::span<std::uint8_t> pixels, int width, int height, int stride,
            MarkerState state, int progress_frame = -1, int fade_step = -1);

  /// Blends the mouse pointer with its tip at pixel (x, y) of the frame, scaled
  /// to the frame like the pill. Gamescope's PipeWire capture carries no pointer
  /// (its capture paints the app's window alone), so a device's stream draws its
  /// own (ADR 0028). A tip near an edge is clipped, never moved.
  void draw_pointer(std::span<std::uint8_t> pixels, int width, int height, int stride, int x, int y);

private:
  struct Scaled {
    int height = 0;
    MarkerImage image;
  };
  const MarkerArt &art_;
  int frame_height_ = 0;
  Scaled badge_;
  std::vector<Scaled> leave_;
  Scaled pointer_;
};

} // namespace couchdogs
