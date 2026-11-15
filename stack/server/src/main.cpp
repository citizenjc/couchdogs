// Couchdogs' Moonlight server (M6a): its own streaming server, built on Wolf's
// MIT protocol library (third_party/wolf/ORIGIN, ADR 0011) with GStreamer
// dropped and libavcodec encoding instead (ADR 0015).
//
// This entry point is a placeholder: Tasks 2 to 10 fill it in (state, HTTP,
// RTSP, packetizer, capture, encoders, sessions).
#include <cstdio>

int main(int /*argc*/, char ** /*argv*/) {
  std::puts("couchdogs-server: Couchdogs' Moonlight server.\n"
            "\n"
            "This build has the protocol library and its tests only; the streaming\n"
            "endpoints arrive in the next M6a tasks. Run the tests with:\n"
            "  docker buildx build --builder couchdogs-builder --target test stack/server");
  return 0;
}
