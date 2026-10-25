# Headless test box: the same stack a server would run.
# mGBA is built from a pinned dev commit: 0.10.5 (latest release) has no --script flag.
FROM debian:trixie-slim

ARG MGBA_COMMIT=fd9dc5c2cbf234365068855851107e762fc6211b
RUN sed -i 's/^Types: deb$/Types: deb deb-src/' /etc/apt/sources.list.d/debian.sources \
 && apt-get update \
 && apt-get build-dep -y mgba \
 && apt-get install -y --no-install-recommends git ca-certificates liblua5.4-dev \
      xvfb xauth ffmpeg xdotool python3 python3-venv python3-numpy python3-opencv \
 && rm -rf /var/lib/apt/lists/*
# The patch: with videoSync, mGBA's painter gave up on a frame it waited 50 ms for, and the emulation thread froze for good.
COPY mgba-painter-retry.patch /src/
RUN git clone https://github.com/mgba-emu/mgba /src/mgba \
 && git -C /src/mgba checkout "$MGBA_COMMIT" \
 && git -C /src/mgba apply /src/mgba-painter-retry.patch \
 && cmake -S /src/mgba -B /src/mgba/build -DCMAKE_BUILD_TYPE=Release \
      -DUSE_FFMPEG=OFF -DBUILD_SDL=OFF -DUSE_DISCORD_RPC=OFF -DCMAKE_INSTALL_PREFIX=/usr/local \
 && cmake --build /src/mgba/build -j"$(nproc)" \
 && cmake --install /src/mgba/build \
 && rm -rf /src/mgba

RUN python3 -m venv --system-site-packages /venv && /venv/bin/pip install --no-cache-dir ollama pytest
ENV PATH=/venv/bin:$PATH TMPDIR=/tmp DISPLAY=:99 QT_QPA_PLATFORM=xcb PYTHONPATH=/repo/harness

# The repo is mounted at /repo; these keep the short paths upstream's docs and our commands use.
RUN ln -s /repo/vendor/aiPlaysPokemon /app && ln -s /repo/web /web

WORKDIR /app
# Run from the mounted repo, so an edit takes effect on restart without a rebuild.
CMD ["sh", "/repo/deploy/start.sh"]
