# syntax=docker/dockerfile:1
# bcd-control: web control for a Uniden BCD996XT, in one container beside the scanner.

# ---- web interface ------------------------------------------------------------------------
FROM node:24-slim AS ui
WORKDIR /src/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY VERSION /src/VERSION
COPY frontend/ ./
RUN npm run build

# ---- Python package -----------------------------------------------------------------------
FROM python:3.13-slim AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /build
COPY pyproject.toml README.md LICENSE ./
COPY bcdcontrol ./bcdcontrol
COPY --from=ui /src/bcdcontrol/static ./bcdcontrol/static
RUN python -m venv /opt/venv && /opt/venv/bin/pip install .

# ---- runtime ------------------------------------------------------------------------------
FROM python:3.13-slim
ARG VERSION=0.0.0+dev
LABEL org.opencontainers.image.title="bcd-control" \
      org.opencontainers.image.description="Web control, live audio and memory programming for the Uniden BCD996XT scanner" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.licenses="MIT"

# alsa-utils: arecord, for the scanner's audio.
RUN apt-get update \
 && apt-get install -y --no-install-recommends alsa-utils \
 && rm -rf /var/lib/apt/lists/*

# Runs as an unprivileged user. Access to the serial port and sound card comes from the
# host groups that own them, added at run time with `group_add` (see docker-compose.yml).
RUN groupadd --system --gid 1000 bcdc \
 && useradd --system --uid 1000 --gid bcdc --home /data --shell /usr/sbin/nologin bcdc \
 && mkdir -p /data && chown bcdc:bcdc /data

COPY --from=build /opt/venv /opt/venv

ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    BCD_DATA=/data \
    BCD_HTTP_PORT=8080

USER bcdc
WORKDIR /data
VOLUME ["/data"]
EXPOSE 8080

HEALTHCHECK --interval=60s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ[\"BCD_HTTP_PORT\"]}/healthz', timeout=4)"

ENTRYPOINT ["bcd-control"]
CMD ["serve"]
