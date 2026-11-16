# syntax=docker/dockerfile:1
# Couchdogs viewer image (couchdogs-viewer:local, ADR 0018): a GStreamer
# pipeline that shows a device screen on the TV. The runner starts it
# (stack/runner/viewer.py); it runs as retro like any app.
FROM couchdogs-base:local

# GStreamer from Fedora 45 (release-repo builds, as the other images) and
# PipeWire's plugin, which must match the base's pipewire-libs, so it is not
# pinned. xwininfo reads the TV's root size.
RUN dnf -y install \
        gstreamer1-plugins-base gstreamer1-plugins-good pipewire-gstreamer \
        xwininfo-1.1.7-2.fc45 \
    && dnf clean all

COPY view.sh /usr/local/bin/couchdogs-view
CMD ["/usr/local/bin/couchdogs-view"]
