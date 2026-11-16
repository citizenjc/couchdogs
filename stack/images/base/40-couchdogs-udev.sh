#!/bin/bash
# Couchdogs: make /run/udev look like a running udev, for pads padd plugs in.
#
# App containers have no udev daemon. libudev (SDL, Dolphin) only listens
# for device events when /run/udev/control exists, and reads a device's
# properties from /run/udev/data. padd sends the events with Wolf's
# fake-udev and writes the data files; this hook prepares the folder, as
# Wolf's per-app `udev` folder does. 777: the app runs as its own user and
# padd's docker exec as root.
#
# Sourced by the image's /entrypoint.sh as root, so no `set -e` or `exit`
# here, and a subshell keeps our variable out of the entrypoint's shell. A
# failure only means pads plugged in later may go unseen; the app still starts.
(
    udev=${COUCHDOGS_UDEV_DIR:-/run/udev}
    mkdir -p "$udev/data" && touch "$udev/control" && chmod -R 777 "$udev"
) || echo "couchdogs: could not prepare /run/udev, pads plugged in later may go unseen" >&2
