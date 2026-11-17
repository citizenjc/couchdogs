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
# (ADR 0030); the same version the store repo's CI signs with. STORE_PUBKEY is
# where the owner's public key goes, and stack/runner/store.pub.README says how
# to add it: the key cannot be in this build context before the owner makes it.
ARG COSIGN=v3.1.4
RUN curl -fsSLo /usr/local/bin/cosign \
        "https://github.com/sigstore/cosign/releases/download/${COSIGN}/cosign-linux-amd64" \
    && echo "424e2c97d0b45fd7a6b608a87f090f35633f4c23ece5f092d48bba11aaf4bbfa  /usr/local/bin/cosign" \
        | sha256sum -c - \
    && chmod 0755 /usr/local/bin/cosign
ENV STORE_PUBKEY=/app/store.pub
RUN pip install --no-cache-dir PyYAML==6.0.3
COPY runner/*.py runner/words.txt /app/
COPY rom-aliases /couchdogs/rom-aliases
# The store builds a redistribute: false app from the index's cached folder
# (ADR 0030); the base it builds on is still this images folder.
COPY images /couchdogs/images
# The household page (compose `web` runs this image) and the shell's code it
# imports for RunnerShell.
COPY web /couchdogs/web
COPY shell /couchdogs/shell
ENV PYTHONUNBUFFERED=1
ENTRYPOINT ["python", "/app/api.py"]
