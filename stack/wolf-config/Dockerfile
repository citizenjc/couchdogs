# One-shot: writes Couchdogs' app entries into Wolf's config.toml (see render.py).
FROM python:3.12-slim
RUN pip install --no-cache-dir tomlkit==0.15.2
WORKDIR /app
COPY render.py roms.py ./
COPY apps/ apps/
ENTRYPOINT ["python", "/app/render.py"]
