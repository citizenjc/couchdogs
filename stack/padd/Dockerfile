# syntax=docker/dockerfile:1
# padd, the pad daemon (ADR 0013). Build context is stack/ (it also copies
# runner/dockerapi.py): `docker build -f padd/Dockerfile stack/`.
#
# Parts, each credited in README.md:
# - fake-udev from the pinned Wolf image (Games on Whales, MIT). It is
#   statically linked, so padd copies it into the couchdogs-tools volume on
#   start and every app container runs it from there. The pinned image has
#   it at /wolf/fake-udev (docker/wolf.Dockerfile; image history:
#   "COPY /wolf/fake-udev /wolf/fake-udev").
# - inputtino's Python bindings (Games on Whales, MIT) at a fixed commit,
#   for the virtual Xbox pads.
# - python-evdev (BSD) for reading the real pads.
# - SDL_GameControllerDB (zlib) at a fixed commit, checksummed: which button
#   is which on each known pad (sdlmap.py, ADR 0014).
ARG WOLF=ghcr.io/games-on-whales/wolf@sha256:47ce7a0b67ee6645d2c6fefd8fdda7fee49a00e327c39597a04e84a0cd052910
ARG PYTHON=python:3.13-slim@sha256:e48f59cdba69a3cbd9ed2cf0f348d90d45a8d350d98134cf1070bc106ee9ed90

FROM ${WOLF} AS wolf

FROM ${PYTHON} AS build
ARG INPUTTINO_COMMIT=d28ec79eb63324e68d73a7de22bcb5ff0a6f6bf8
ARG EVDEV_VERSION=2.0.0
RUN apt-get update \
    && apt-get install -y --no-install-recommends cmake g++ make pkg-config libevdev-dev git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
RUN git init -q /src/inputtino \
    && git -C /src/inputtino fetch -q --depth 1 https://github.com/games-on-whales/inputtino.git "${INPUTTINO_COMMIT}" \
    && git -C /src/inputtino checkout -q FETCH_HEAD
# libinputtino is linked into the bindings' module (static), so the runtime
# image needs only libevdev.
RUN pip wheel --no-cache-dir -w /wheels \
      --config-settings=cmake.define.BUILD_SHARED_LIBS=OFF /src/inputtino/bindings/python \
    && pip wheel --no-cache-dir -w /wheels "evdev==${EVDEV_VERSION}"

FROM ${PYTHON}
RUN apt-get update \
    && apt-get install -y --no-install-recommends libevdev2 \
    && rm -rf /var/lib/apt/lists/*
RUN --mount=type=bind,from=build,source=/wheels,target=/wheels \
    pip install --no-cache-dir --no-index /wheels/*.whl
COPY --from=wolf /wolf/fake-udev /usr/local/bin/fake-udev
ADD --checksum=sha256:e0e58f7dc4f2416823519160b2d419eaace68bcfc8f670132a65d4684c14854b https://raw.githubusercontent.com/mdqinc/SDL_GameControllerDB/9d63598d49a62b19580fc63aed6cdf906be8e1d6/gamecontrollerdb.txt /app/gamecontrollerdb.txt
COPY runner/dockerapi.py padd/router.py padd/hotplug.py padd/sdlmap.py padd/peripherals.py padd/padd.py /app/
ENV PYTHONUNBUFFERED=1
ENTRYPOINT ["python", "/app/padd.py"]
