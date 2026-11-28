# syntax=docker/dockerfile:1
# The runner (ADR 0013): starts app containers from recipes, keeps the memory
# budget, sets which app is in front on the screen, and serves Home
# Assistant's control API. Build context is stack/ (it also copies the files
# the runner and the web page read: recipes, the app image folders the store
# builds from, rom-aliases, web, shell):
# `docker build -f runner/Dockerfile stack/`.
ARG PYTHON=python:3.13-slim@sha256:e48f59cdba69a3cbd9ed2cf0f348d90d45a8d350d98134cf1070bc106ee9ed90
FROM ${PYTHON}
# xprop and xwininfo (x11-utils) and xdotool: focus on the screen's Gamescope.
# docker-cli and docker-buildx: the store's installs are buildx builds driven
# from inside the runner (ADR 0020). The daemon itself is the host's, through
# the mounted socket; these are only the client and its buildx plugin
# (Debian's names, and the plugin lands where docker finds it).
# curl is for cosign below, pinned by version and its own sha256 like the base.
RUN apt-get update \
    && apt-get install -y --no-install-recommends x11-utils xdotool docker-cli docker-buildx curl \
    && rm -rf /var/lib/apt/lists/*
# cosign verifies the store's index and each pulled app before anything runs
# (ADR 0030); the same version the store repo's CI signs with. store.pub is the
# store's public key; a fork with its own store replaces that file.
ARG COSIGN=v3.1.4
RUN curl -fsSLo /usr/local/bin/cosign \
        "https://github.com/sigstore/cosign/releases/download/${COSIGN}/cosign-linux-amd64" \
    && echo "424e2c97d0b45fd7a6b608a87f090f35633f4c23ece5f092d48bba11aaf4bbfa  /usr/local/bin/cosign" \
        | sha256sum -c - \
    && chmod 0755 /usr/local/bin/cosign
ENV STORE_PUBKEY=/app/store.pub
# jeepney: the host's system D-Bus for Bluetooth (ADR 0038), pure Python.
RUN pip install --no-cache-dir PyYAML==6.0.3 jeepney==0.9.0
COPY runner/*.py runner/store.pub /app/
COPY rom-aliases /couchdogs/rom-aliases
# The store builds a redistribute: false app from the index's cached folder
# (ADR 0030); the base it builds on is still this images folder.
COPY images /couchdogs/images
# The household page (compose `web` runs this image) and the shell's code it
# imports for RunnerShell.
COPY web /couchdogs/web
COPY shell /couchdogs/shell
# The third-party notice (ADR 0045): this image is Debian, not built on
# couchdogs-base, so it takes the one tool through the `hooks` named context
# (stack/images/base). cosign's licence is fetched at the same pinned release
# as the binary above; pip packages are listed by the tool.
COPY --from=hooks --chmod=755 couchdogs-notice /usr/local/bin/couchdogs-notice
COPY --chmod=644 runner/third-party.yaml /usr/share/licenses/couchdogs/third-party.yaml
ADD --checksum=sha256:c71d239df91726fc519c6eb72d318ec65820627232b2f796219e87dcf35d0ab4 https://raw.githubusercontent.com/sigstore/cosign/v3.1.4/LICENSE /usr/share/licenses/couchdogs/cosign-LICENSE
RUN couchdogs-notice
ENV PYTHONUNBUFFERED=1
ENTRYPOINT ["python", "/app/api.py"]
