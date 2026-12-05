set -eu

version=8.1.4
fingerprint=FCF986EA15E6E293A5644F10B4322F04D67658D8
archive="ffmpeg-$version.tar.xz"
prefix=/opt/ffmpeg
export GNUPGHOME="$(mktemp -d)"
trap 'rm -rf "$GNUPGHOME"' EXIT

curl -fsSLO https://ffmpeg.org/ffmpeg-devel.asc
curl -fsSLO "https://ffmpeg.org/releases/$archive"
curl -fsSLO "https://ffmpeg.org/releases/$archive.asc"
printf '%s  %s\n' 8155bdaf6640bfcec206d543a152832d1737a225eb64edf7d9e4f912f0f04bac "$archive" | sha256sum --check
gpg --batch --import ffmpeg-devel.asc
gpg --batch --export "$fingerprint" > release.gpg
gpgv --keyring "$PWD/release.gpg" "$archive.asc" "$archive"

tar -xf "$archive"
cd "ffmpeg-$version"
./configure --prefix="$prefix" --enable-shared --disable-static --enable-rpath \
    --disable-doc --disable-ffplay --disable-autodetect --disable-devices \
    --enable-indev=lavfi --enable-gpl --enable-pic --toolchain=hardened \
    --enable-zlib --enable-bzlib --enable-lzma \
    --enable-libmp3lame --enable-libvorbis --enable-libopus --enable-libx264 \
    --enable-libvpx --enable-libdav1d --enable-libaom --enable-libx265 \
    --enable-libopenjpeg --enable-libwebp
make -j "$(nproc)"
make install

license_dir="$prefix/share/ffmpeg-source"
install -d "$license_dir"
install -m 644 "../$archive" "../$archive.asc" COPYING.GPLv2 "$license_dir"
install -m 644 /usr/local/src/build-ffmpeg.sh "$license_dir"
rm -rf "$prefix/include" "$prefix/lib/pkgconfig"
