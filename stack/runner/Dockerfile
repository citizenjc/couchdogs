# syntax=docker/dockerfile:1
# The runner (ADR 0013): starts app containers from recipes, keeps the memory
# budget, sets which app is in front on the screen, and serves Home
# Assistant's control API. Build context is stack/ (it also copies
# wolf-config's ROM folder matching and rom-aliases):
# `docker build -f runner/Dockerfile stack/`.
ARG PYTHON=python:3.13-slim@sha256:e48f59cdba69a3cbd9ed2cf0f348d90d45a8d350d98134cf1070bc106ee9ed90
FROM ${PYTHON}
# xprop and xwininfo (x11-utils) and xdotool: focus on the screen's Gamescope.
RUN apt-get update \
    && apt-get install -y --no-install-recommends x11-utils xdotool \
    && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir PyYAML==6.0.3 tomlkit==0.15.2
COPY runner/*.py wolf-config/render.py wolf-config/roms.py /app/
COPY rom-aliases /couchdogs/rom-aliases
ENV PYTHONUNBUFFERED=1
ENTRYPOINT ["python", "/app/api.py"]
