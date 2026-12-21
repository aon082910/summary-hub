# Summary-Hub: web UI + queue workers. Multi-arch (linux/amd64 for Unraid, linux/arm64 for the Pi).
FROM python:3.13-slim

# 1 = add faster-whisper (offline speech to text, about +400 MB; not useful on the Pi)
ARG WITH_LOCAL_STT=0

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    SUMMARY_HUB_LIBRARY=/library \
    SUMMARY_HUB_PROCESSING=/processing \
    SUMMARY_HUB_DATA=/config \
    SUMMARY_HUB_PORT=20170 \
    XDG_CACHE_HOME=/config/cache \
    HF_HOME=/config/cache/huggingface \
    PUID=99 \
    PGID=100 \
    UMASK=002

RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg gosu tini ca-certificates \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install ".[mcp]" \
 && if [ "$WITH_LOCAL_STT" = "1" ]; then pip install ".[local]"; fi \
 && summary-hub --version \
 && python -c "import summary_hub.aon_signin.one_account, summary_hub.aon_signin.seal, summary_hub.aon_signin.sso, segno, cryptography"

COPY docker/entrypoint.sh /entrypoint.sh
RUN chmod 755 /entrypoint.sh

EXPOSE 20170
VOLUME ["/library", "/processing", "/config"]
HEALTHCHECK --interval=60s --timeout=10s --start-period=30s --retries=3 \
  CMD python -c "import os,urllib.request;urllib.request.urlopen('http://127.0.0.1:%s/healthz' % os.environ.get('SUMMARY_HUB_PORT','20170'),timeout=5)" || exit 1

ENTRYPOINT ["tini", "--", "/entrypoint.sh"]
CMD ["summary-hub", "serve"]
