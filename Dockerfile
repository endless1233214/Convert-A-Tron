FROM ubuntu:26.04@sha256:a8417def3fc37c2d8cf513fe69ef871d415a45a27847779fae461c5047710edd
ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATA_DIR=/data \
    REQUIRE_WORKER_ISOLATION=1 \
    PATH=/opt/venv/bin:$PATH
# Use the tiny unprivileged init to reap orphaned converter descendants,
# not the Ubuntu base's unused Pebble service manager.
RUN apt-get update && apt-get install -y --no-install-recommends \
    python3 python3-venv libseccomp2 tini \
    ffmpeg libreoffice-core libreoffice-writer libreoffice-calc libreoffice-impress \
    poppler-utils ca-certificates fonts-dejavu-core \
    && rm -f /usr/bin/pebble \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN python3 -m venv /opt/venv \
    && pip install --no-cache-dir --upgrade pip==26.3 \
    && pip install --no-cache-dir -r requirements.txt \
    && pip uninstall --yes pip
COPY app ./app
RUN mkdir -p /data/jobs && chown -R 568:568 /app /data
USER 568:568
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health')"
ENTRYPOINT ["/usr/bin/tini","-s","--"]
CMD ["uvicorn","app.main:app","--host","0.0.0.0","--port","8080","--proxy-headers"]
