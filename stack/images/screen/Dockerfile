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
RUN dnf -y install \
        gamescope-3.16.29-1.fc45 \
        pipewire wireplumber pipewire-pulseaudio pipewire-alsa pulseaudio-utils \
        pipewire-utils \
        xprop-1.2.8-6.fc45 xwininfo-1.1.7-2.fc45 xhost-1.0.10-3.fc45 \
    && dnf clean all

# Root: Gamescope is DRM master of the TV output. The entrypoint still runs
# the cont-init hooks, it just does not drop to retro.
ENV COUCHDOGS_RUN_AS=root
# The base's HOME is retro's; PipeWire and WirePlumber keep their state under
# root's own home here.
ENV HOME=/root
WORKDIR /root
