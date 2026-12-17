FROM debian:bookworm-slim AS speech
RUN apt-get update && apt-get install -y --no-install-recommends build-essential cmake curl ca-certificates
WORKDIR /src
RUN curl -fsSL --retry 3 https://codeload.github.com/ggml-org/whisper.cpp/tar.gz/refs/tags/v1.8.2 -o src.tar.gz \
    && echo "bcee25589bb8052d9e155369f6759a05729a2022d2a8085c1aa4345108523077  src.tar.gz" | sha256sum -c - \
    && tar xf src.tar.gz --strip-components=1 \
    && cmake -B build -DGGML_NATIVE=OFF -DBUILD_SHARED_LIBS=OFF -DWHISPER_BUILD_TESTS=OFF \
    && cmake --build build -j2 --target whisper-cli
RUN curl -fsSL --retry 3 https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-base-q5_1.bin -o model.bin \
    && echo "422f1ae452ade6f30a004d7e5c6a43195e4433bc370bf23fac9cc591f01a8898  model.bin" | sha256sum -c - \
    && curl -fsSL --retry 3 https://huggingface.co/ggml-org/whisper-vad/resolve/main/ggml-silero-v5.1.2.bin -o vad.bin \
    && echo "29940d98d42b91fbd05ce489f3ecf7c72f0a42f027e4875919a28fb4c04ea2cf  vad.bin" | sha256sum -c -

FROM oven/bun:1 AS bun
FROM python:3.15-slim-bookworm
COPY --from=bun /usr/local/bin/bun /usr/local/bin/bun
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg libgomp1 ca-certificates \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY --from=speech /src/build/bin/whisper-cli /usr/local/bin/
COPY --from=speech /src/model.bin /src/vad.bin /opt/whisper/
COPY . .
ENV PYTHONUNBUFFERED=1 \
    DATA_DIR=/data/flaviobot
# Falha o build se alguma ferramenta essencial estiver ausente.
RUN whisper-cli --help && ffmpeg -version >/dev/null && ffprobe -version >/dev/null && bun --version && yt-dlp --version && gallery-dl --version \
    && python -m py_compile bot.py
CMD ["python", "-u", "bot.py"]
