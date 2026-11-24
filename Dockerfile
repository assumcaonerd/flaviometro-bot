FROM oven/bun:1 AS bun
FROM python:3.12-slim-bookworm
COPY --from=bun /usr/local/bin/bun /usr/local/bin/bun
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg ca-certificates \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
ENV PYTHONUNBUFFERED=1 \
    DATA_DIR=/data/flaviobot
# Falha o build se alguma ferramenta essencial estiver ausente.
RUN ffmpeg -version >/dev/null && ffprobe -version >/dev/null && bun --version && yt-dlp --version && gallery-dl --version \
    && python -m py_compile bot.py
CMD ["python", "-u", "bot.py"]
