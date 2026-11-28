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
# - faster-whisper (MIT, SYSTRAN) and CTranslate2 (MIT) with OpenAI's Whisper
#   `base` weights (MIT), for the voice service that also runs from this image
#   (ADR 0042): the model is baked in here and loaded offline at start.
# - jeepney (MIT), the pure-Python system D-Bus client the voice service uses
#   to reach the host's BlueZ; its remote voice protocol (ATVV) is Google's,
#   spoken from the wire, not copied.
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
# Voice's packages and model come before any app code: changing padd or voice
# must not download the model again. numpy plays Whisper's float audio.
ARG FASTER_WHISPER=1.2.1
ARG NUMPY=2.5.5
ARG HF_REVISION=ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66
RUN pip install --no-cache-dir "faster-whisper==${FASTER_WHISPER}" "jeepney==0.9.0" "numpy==${NUMPY}"
RUN python -c "from huggingface_hub import snapshot_download; snapshot_download('Systran/faster-whisper-base', revision='${HF_REVISION}', cache_dir='/models', allow_patterns=['config.json', 'preprocessor_config.json', 'model.bin', 'tokenizer.json', 'vocabulary.*'])"
COPY --from=wolf /wolf/fake-udev /usr/local/bin/fake-udev
ADD --checksum=sha256:e0e58f7dc4f2416823519160b2d419eaace68bcfc8f670132a65d4684c14854b https://raw.githubusercontent.com/mdqinc/SDL_GameControllerDB/9d63598d49a62b19580fc63aed6cdf906be8e1d6/gamecontrollerdb.txt /app/gamecontrollerdb.txt
COPY runner/dockerapi.py padd/router.py padd/hotplug.py padd/sdlmap.py padd/peripherals.py padd/padd.py /app/
# Voice's modules are a layer of their own, after padd's: a voice change does
# not touch padd's code, and neither re-runs the model download above.
COPY voice/adpcm.py voice/endpoint.py voice/atvv.py voice/stt.py voice/bluez.py voice/voice.py /app/
# The third-party notice (ADR 0045). This image is Debian, not built on
# couchdogs-base, so it takes the one tool through the `hooks` named context
# (stack/images/base). The wheel and model built above have no PyPI or
# package-manager row, so they are declared with their own licence texts;
# fake-udev comes from the pinned Wolf image and keeps Wolf's MIT text.
COPY --from=hooks --chmod=755 couchdogs-notice /usr/local/bin/couchdogs-notice
COPY --chmod=644 padd/third-party.yaml /usr/share/licenses/couchdogs/third-party.yaml
ADD --checksum=sha256:bded399c768b6010c8dc70c5e5b4740ee10d9a2ef23773df8c215ab986bf12ac https://raw.githubusercontent.com/games-on-whales/inputtino/d28ec79eb63324e68d73a7de22bcb5ff0a6f6bf8/LICENSE /usr/share/licenses/couchdogs/inputtino-LICENSE
COPY --chmod=644 server/third_party/wolf/LICENSE /usr/share/licenses/couchdogs/wolf-LICENSE
ADD --checksum=sha256:97f35b302b361680ec1e891e95d2d52097bb95abff361434916d99dc1305f127 https://raw.githubusercontent.com/mdqinc/SDL_GameControllerDB/9d63598d49a62b19580fc63aed6cdf906be8e1d6/LICENSE /usr/share/licenses/couchdogs/SDL_GameControllerDB-LICENSE
ADD --checksum=sha256:b5d65a59060e68c4ff940e1eddfa6f94b2d68fdf58ed7f4dd57721c997e35e9d https://raw.githubusercontent.com/openai/whisper/v20240930/LICENSE /usr/share/licenses/couchdogs/whisper-base-LICENSE
RUN couchdogs-notice
# The model is on disk: never ask Hugging Face at run time.
ENV PYTHONUNBUFFERED=1 HF_HUB_OFFLINE=1
ENTRYPOINT ["python", "/app/padd.py"]
