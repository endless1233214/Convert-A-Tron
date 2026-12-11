ARG UBUNTU_IMAGE=ubuntu:26.04@sha256:a8417def3fc37c2d8cf513fe69ef871d415a45a27847779fae461c5047710edd
FROM $UBUNTU_IMAGE AS ffmpeg-build
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates curl gnupg gpgv make gcc libc6-dev pkg-config nasm xz-utils \
    zlib1g-dev libbz2-dev liblzma-dev libmp3lame-dev libvorbis-dev libopus-dev \
    libx264-dev libvpx-dev libdav1d-dev libaom-dev libx265-dev libopenjp2-7-dev libwebp-dev \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /build
COPY scripts/build-ffmpeg.sh /usr/local/src/
RUN sh /usr/local/src/build-ffmpeg.sh

FROM $UBUNTU_IMAGE AS freetype-build
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates curl gnupg gpgv make gcc libc6-dev pkg-config xz-utils \
    zlib1g-dev libbz2-dev libpng-dev libbrotli-dev libharfbuzz-dev
WORKDIR /build
COPY scripts/build-freetype.sh scripts/freetype-release-key.asc /usr/local/src/
RUN sh /usr/local/src/build-freetype.sh

FROM $UBUNTU_IMAGE AS openjpeg-build
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential ca-certificates cmake curl debhelper dpkg-dev help2man patch \
    liblcms2-dev libpng-dev libtiff-dev xz-utils zlib1g-dev
WORKDIR /build
COPY scripts/build-openjpeg.sh scripts/openjpeg-osv-2025-219.patch scripts/openjpeg-header-allocation.patch /usr/local/src/
RUN sh /usr/local/src/build-openjpeg.sh

FROM $UBUNTU_IMAGE AS office-build
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    autoconf automake bison ca-certificates cpio curl dpkg-dev flex g++ gcc gperf make patch perl pkgconf \
    python3 unzip xz-utils zip zlib1g-dev libabsl-dev libcppunit-dev libdragonbox-dev libfast-float-dev \
    libfontconfig-dev libfreetype-dev libglib2.0-dev libharfbuzz-dev libicu-dev libjpeg-dev \
    liblcms2-dev libnss3-dev libopenjp2-7-dev libpng-dev libxml2-utils meson ninja-build
WORKDIR /build
COPY scripts/build-office-pdfium.sh scripts/libreoffice-pdfium-agg.patch scripts/libreoffice-pdfium-parser.patch scripts/libreoffice-ppa.asc /usr/local/src/
RUN bash /usr/local/src/build-office-pdfium.sh


FROM $UBUNTU_IMAGE
ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATA_DIR=/data \
    REQUIRE_WORKER_ISOLATION=1 \
    PATH=/opt/venv/bin:$PATH
# Use the tiny unprivileged init to reap orphaned converter descendants,
# not the Ubuntu base's unused Pebble service manager.
RUN --mount=type=bind,from=openjpeg-build,source=/out,target=/mnt/openjpeg \
    --mount=type=bind,from=office-build,source=/out,target=/mnt/office \
    apt-get update -o APT::Update::Error-Mode=any \
    && apt-get install -y --no-install-recommends ca-certificates \
    && office_version=$(cat /mnt/office/version) \
    && printf '%s\n' 'deb [signed-by=/mnt/office/ppa.asc] https://ppa.launchpadcontent.net/libreoffice/ppa/ubuntu resolute main' \
        > /etc/apt/sources.list.d/libreoffice-build.list \
    && printf '%s\n' 'Package: src:libreoffice' 'Pin: origin "ppa.launchpadcontent.net"' 'Pin-Priority: 501' '' \
        'Package: *' 'Pin: origin "ppa.launchpadcontent.net"' 'Pin-Priority: -1' \
        > /etc/apt/preferences.d/libreoffice-build \
    && apt-get update -o APT::Update::Error-Mode=any && apt-get install -y --no-install-recommends \
    python3 python3-venv libseccomp2 tini libexpat1 \
    libaom3 libdav1d7 libmp3lame0 libvorbisenc2 libopus0 libx264-165 libvpx12 \
    libx265-215 /mnt/openjpeg/libopenjp2-7.deb libwebpmux3 libwebp7 libbrotli1 \
    /mnt/office/libreoffice-core.deb "libreoffice-writer=$office_version" \
    "libreoffice-calc=$office_version" "libreoffice-impress=$office_version" \
    fonts-dejavu-core libpng16-16t64 libbz2-1.0 \
    && dpkg-query -W -f='${db:Status-Abbrev}\t${binary:Package}\t${source:Package}\n' \
       | awk '$1 == "ii" && ($3 == "util-linux" || $3 == "perl" || $3 == "glibc") { print $2 }' \
       | xargs -r apt-get install -y --only-upgrade \
    && dpkg --compare-versions "$(dpkg-query -W -f='${Version}' libc6)" ge 2.43-2ubuntu2.8 \
    && sha256sum -c /mnt/office/evidence/runtime.sha256 \
    && rm /etc/apt/sources.list.d/libreoffice-build.list /etc/apt/preferences.d/libreoffice-build \
    && rm -f /usr/bin/pebble \
    && rm /usr/lib/libreoffice/program/xpdfimport \
    && dpkg-query -L libpoppler156 | awk '/\/libpoppler\.so\./ { print }' | xargs -r rm -- \
    && rm -rf /var/lib/apt/lists/*
COPY --from=ffmpeg-build /opt/ffmpeg /opt/ffmpeg
COPY --from=freetype-build /opt/parser-libs/lib/libfreetype.so.6* /opt/parser-libs/lib/
COPY --from=freetype-build /opt/parser-libs/share/freetype-source /opt/parser-libs/share/freetype-source
COPY --from=openjpeg-build /out/source /opt/parser-libs/share/openjpeg-source
COPY --from=office-build /out/evidence /opt/parser-libs/share/libreoffice-source
RUN ln -s /opt/ffmpeg/bin/ffmpeg /opt/ffmpeg/bin/ffprobe /usr/bin/
WORKDIR /app
COPY requirements.txt requirements.lock ./
COPY scripts/link_pillow_libraries.py /usr/local/src/
RUN python3 -m venv /opt/venv \
    && pip install --no-cache-dir --upgrade pip==26.3 \
    && pip install --no-cache-dir -r requirements.txt -c requirements.lock \
    && python /usr/local/src/link_pillow_libraries.py \
    && pip check > /opt/venv/dependency-check.txt \
    && pip uninstall --yes pip
COPY app ./app
RUN mkdir -p /data/jobs && chown -R 568:568 /app /data
USER 568:568
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health')"
ENTRYPOINT ["/usr/bin/tini","-s","--"]
CMD ["uvicorn","app.main:app","--host","0.0.0.0","--port","8080","--proxy-headers"]
