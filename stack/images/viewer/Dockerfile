# syntax=docker/dockerfile:1
# Couchdogs viewer image (couchdogs-viewer:local, ADR 0018): a GStreamer
# pipeline that shows a device screen on the TV. The runner starts it
# (stack/runner/viewer.py); it runs as retro like any app.
#
# Built from stack/ (`-f images/viewer/Dockerfile`), like the runner: the
# "On <device>" marker is drawn by the server's own marker script with the home
# screen's font, so both sides of a join look alike.
FROM couchdogs-base:local

# GStreamer from Fedora 45 (release-repo builds, as the other images) and
# PipeWire's plugin, which must match the base's pipewire-libs, so it is not
# pinned. xwininfo reads the TV's root size; xprop tells view.py when the
# viewer is in front. python3-gobject runs the pipeline
# (view.py swaps the marker's pill for its glyph); python3-pillow draws the
# marker at start; gdkpixbufoverlay (plugins-good) shows it.
RUN dnf -y install \
        gstreamer1-plugins-base gstreamer1-plugins-good pipewire-gstreamer \
        python3-gobject python3-pillow \
        xprop-1.2.8-6.fc45 xwininfo-1.1.7-2.fc45 \
    && dnf clean all

# The pill's one art module (ADR 0033) is beside the screen's overlay, because
# the screen image is built from stack/images/screen alone; the viewer copies it
# next to make_marker.py, which imports it.
COPY server/brand/make_marker.py images/screen/pill.py images/viewer/view.py /usr/local/lib/couchdogs/
# Quicksand Bold, SIL OFL 1.1 (its licence travels with it).
COPY shell/web/brand/Quicksand-Bold.ttf shell/web/brand/OFL.txt /usr/local/share/couchdogs/
COPY images/viewer/view.sh /usr/local/bin/couchdogs-view
# The third-party notice (ADR 0045): packages and our own code, so it only runs.
RUN couchdogs-notice
CMD ["/usr/local/bin/couchdogs-view"]
