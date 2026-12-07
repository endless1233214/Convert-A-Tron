#!/bin/sh
set -eu

archive=freetype-2.15.0.tar.xz
prefix=/opt/parser-libs
url=https://download.savannah.gnu.org/releases/freetype
curl --fail --silent --show-error --location --retry 3 --remote-name "$url/$archive"
curl --fail --silent --show-error --location --retry 3 --remote-name "$url/$archive.sig"
echo "93cd47eb719c325107f2d3cf087d06299e944c3b48a40b55537302304dea1dd5  $archive" | sha256sum --check
gpg --batch --dearmor </usr/local/src/freetype-release-key.asc > release.gpg
gpgv --status-fd 1 --keyring "$PWD/release.gpg" "$archive.sig" "$archive" > signature.status
grep -q '^\[GNUPG:\] VALIDSIG E30674707856409FF1948010BE6C3AAC63AD8E3F ' signature.status

tar -xf "$archive"
cd freetype-2.15.0
./configure --prefix="$prefix" --disable-static --with-zlib=yes --with-bzip2=yes \
    --with-png=yes --with-brotli=yes --with-harfbuzz=yes
make -j"$(nproc)"
make install

evidence="$prefix/share/freetype-source"
install -d "$evidence"
install -m 644 ../"$archive" ../"$archive.sig" ../signature.status \
    /usr/local/src/build-freetype.sh /usr/local/src/freetype-release-key.asc docs/FTL.TXT docs/GPLv2.TXT "$evidence"
# Qualify only the shared ABI and keep authenticated corresponding source.
find "$prefix/lib" -maxdepth 1 -name '*.la' -delete
