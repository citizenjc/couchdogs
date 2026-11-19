# syntax=docker/dockerfile:1
# Couchdogs screen image (couchdogs-screen:local): Gamescope on the TV output
# and the PipeWire every app on that screen plays through. The service that
# runs it (compose `screen-tv`) supplies the command.
FROM couchdogs-base:local

# Pinned where the version is the behaviour. Gamescope 3.16.29 is Fedora 45's
# release build and, with no update published, the one in the Firefox image
# that passed on the TV. Release-repo builds never leave the mirrors, so the
# pins keep working after updates land. PipeWire is not pinned: its packages
# must match the base's pipewire-libs exactly. pipewire-utils is pw-cli,
# which the runner execs here to see that a device screen is streaming.
# gtk3 and python3-gobject are the status pill's drawer (ADR 0019's window,
# ADR 0033's daemon), unpinned: PyGObject must match the distro GTK, and the
# drawer only uses stable GTK3 calls.
RUN dnf -y install \
        gamescope-3.16.29-1.fc45 \
        pipewire wireplumber pipewire-pulseaudio pipewire-alsa pulseaudio-utils \
        pipewire-utils \
        gtk3 python3-gobject \
        xprop-1.2.8-6.fc45 xwininfo-1.1.7-2.fc45 xhost-1.0.10-3.fc45 \
        libXtst \
    && dnf clean all

# The base's udev hook makes /run/udev writable for padd's pads. The screen
# binds the host's /run/udev read-only (Gamescope reads it), so the hook would
# fail there and aim `chmod -R 777` at the host's tree; the screen has no pads.
RUN rm /etc/cont-init.d/40-couchdogs-udev.sh

# Root: Gamescope is DRM master of the TV output. The entrypoint still runs
# the cont-init hooks, it just does not drop to retro.
ENV COUCHDOGS_RUN_AS=root
# The base's HOME is retro's; PipeWire and WirePlumber keep their state under
# root's own home here.
ENV HOME=/root
WORKDIR /root

# The screen's command (compose `screen-tv`, and the runner's device screens).
COPY --chmod=755 entry.sh /usr/local/bin/couchdogs-screen
# The status pill over a running app (ADR 0033): one daemon per screen, started
# by entry.sh's Gamescope child, fed by datagrams from the runner. The art is
# pill.py, the one module the server's PNGs and the viewer use too.
# entry.sh calls it couchdogs-overlay; pill.py sits beside it so its import works.
COPY --chmod=755 overlay.py /usr/local/bin/couchdogs-overlay
COPY --chmod=644 pill.py /usr/local/bin/pill.py
# Touch, mouse and keys into this screen's X apps (ADR 0028); the child
# Gamescope runs starts it. It needs libXtst (XTest).
COPY --chmod=755 input.py /usr/local/bin/couchdogs-input
