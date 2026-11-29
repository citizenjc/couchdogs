# syntax=docker/dockerfile:1
# Couchdogs screen image (couchdogs-screen:local): Gamescope on the TV output
# and the PipeWire every app on that screen plays through. The service that
# runs it (compose `screen-tv`) supplies the command.

# Gamescope 3.16.29 rebuilt from Fedora's own source package with four patches.
# gamescope/pipewire-dequeue-lock.patch (ADR 0035): unpatched, a capture
# consumer leaving or renegotiating can free the buffer Gamescope is about to
# paint, and Gamescope crashes in radv (seen on device screens, core dumps
# showed paint_pipewire -> vulkan_screenshot).
# gamescope/capture-without-overlay.patch (ADR 0036): the notices' overlay
# window stays out of the capture, so a guest that joins a screen never sees
# that screen's notices.
# gamescope/pipewire-still-screen.patch (ADR 0035): a reader that connects to
# a still screen gets a frame at once (unpatched it waited for the next change,
# so a TV joining an idle device showed nothing for seconds).
# gamescope/xtest-pointer-focus.patch (ADR 0035): a focus change or a popup
# (a tooltip, a menu) leaves X's pointer where XTest put it (unpatched it
# moved back to where Gamescope last saw it, so a device's clicks landed away
# from the pointer its stream draws).
# The dist tag marks the build as ours.
FROM couchdogs-base:local AS gamescope
RUN dnf -y install rpm-build dnf5-plugins && dnf clean all
WORKDIR /build
COPY gamescope/pipewire-dequeue-lock.patch gamescope/capture-without-overlay.patch gamescope/pipewire-still-screen.patch gamescope/xtest-pointer-focus.patch /build/
RUN set -eu; \
    dnf -y download --source --enablerepo=fedora-source gamescope-3.16.29-1.fc45; \
    rpm -i --define "_topdir /build/rpm" gamescope-3.16.29-1.fc45.src.rpm; \
    cp pipewire-dequeue-lock.patch rpm/SOURCES/couchdogs-pipewire-dequeue-lock.patch; \
    cp capture-without-overlay.patch rpm/SOURCES/couchdogs-capture-without-overlay.patch; \
    cp pipewire-still-screen.patch rpm/SOURCES/couchdogs-pipewire-still-screen.patch; \
    cp xtest-pointer-focus.patch rpm/SOURCES/couchdogs-xtest-pointer-focus.patch; \
    sed -i '0,/^%description/s//Patch9001:      couchdogs-pipewire-dequeue-lock.patch\nPatch9002:      couchdogs-capture-without-overlay.patch\nPatch9003:      couchdogs-pipewire-still-screen.patch\nPatch9004:      couchdogs-xtest-pointer-focus.patch\n\n%description/' rpm/SPECS/gamescope.spec; \
    grep -q '^Patch9001:' rpm/SPECS/gamescope.spec; \
    grep -q '^Patch9002:' rpm/SPECS/gamescope.spec; \
    grep -q '^Patch9003:' rpm/SPECS/gamescope.spec; \
    grep -q '^Patch9004:' rpm/SPECS/gamescope.spec; \
    dnf -y builddep --define "dist .fc45" rpm/SPECS/gamescope.spec; \
    rpmbuild --define "_topdir /build/rpm" --define "dist .fc45.couchdogs4" --nocheck -bb rpm/SPECS/gamescope.spec; \
    mkdir /rpms; \
    find rpm/RPMS -name '*.rpm' ! -name '*debug*' -exec cp {} /rpms/ \;; \
    ls /rpms; \
    ls /rpms | grep -q '^gamescope-3.16.29-1.fc45.couchdogs4'

FROM couchdogs-base:local

# Pinned where the version is the behaviour. Gamescope 3.16.29 is Fedora 45's
# release build, patched above; it is the one in the Firefox image that passed
# on the TV. Release-repo builds never leave the mirrors, so the pins keep
# working after updates land. PipeWire is not pinned: its packages
# must match the base's pipewire-libs exactly. pipewire-utils is pw-cli,
# which the runner execs here to see that a device screen is streaming.
# gtk3 and python3-gobject are the status pill's drawer (ADR 0019's window,
# ADR 0033's daemon), unpinned: PyGObject must match the distro GTK, and the
# drawer only uses stable GTK3 calls.
RUN --mount=type=bind,from=gamescope,source=/rpms,target=/rpms \
    dnf -y install \
        /rpms/*.rpm \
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

# The third-party notice (ADR 0045). Gamescope is rebuilt here from Fedora's
# source with our patches, so it is declared and its own licence text is fetched
# at the same upstream tag.
COPY --chmod=644 third-party.yaml /usr/share/licenses/couchdogs/third-party.yaml
ADD --checksum=sha256:907dd845489cd09c25f18b6819f476805285e2adcad8c099e3506260023e9e5f https://raw.githubusercontent.com/ValveSoftware/gamescope/3.16.29/LICENSE /usr/share/licenses/couchdogs/gamescope-LICENSE
RUN couchdogs-notice
