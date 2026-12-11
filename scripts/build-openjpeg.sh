#!/bin/sh
set -eu

version=2.5.4-1ubuntu0.2
archive=https://archive.ubuntu.com/ubuntu/pool/main/o/openjpeg2
patch_file=/usr/local/src/openjpeg-osv-2025-219.patch
allocation_patch=/usr/local/src/openjpeg-header-allocation.patch
for file in "openjpeg2_$version.dsc" "openjpeg2_$version.debian.tar.xz" openjpeg2_2.5.4.orig.tar.xz; do
    curl --fail --silent --show-error --location "$archive/$file" --output "$file"
done

# Pinned with the signed Ubuntu source index and the Pillow 13.0.0 build recipe.
sha256sum --check <<'SHA256'
7f89812d5ecff9a6327064cdc14d87c49af2d7ae2684a4b434d7ceac971ba1c5  openjpeg2_2.5.4-1ubuntu0.2.dsc
228a50fee11ed0b0d930e73db5e07129e442f35c804f4e69f00eaf5be345299f  openjpeg2_2.5.4-1ubuntu0.2.debian.tar.xz
6f6cf917e9587bc2df83aee5b51aa22dd56111640b3bad290b93443b6a4682b7  openjpeg2_2.5.4.orig.tar.xz
6b0a9250ec038826a811a7eb6ea1aa59abf42d6d562042cdfddb29c7ad98ef4e  /usr/local/src/openjpeg-osv-2025-219.patch
281cbefea6443e7c08ca503f42772a01ed728ba110066aae31fcad85b9b136a9  /usr/local/src/openjpeg-header-allocation.patch
SHA256

install -d /out/source
install -m 644 openjpeg2_*.dsc openjpeg2_*.tar.xz "$patch_file" "$allocation_patch" /usr/local/src/build-openjpeg.sh /out/source/
dpkg-source --no-check -x "openjpeg2_$version.dsc" source
cd source
patch --batch --forward --fuzz=0 -p0 < "$patch_file"
patch --batch --forward --fuzz=0 -p0 < "$allocation_patch"
{
    printf 'openjpeg2 (%s+cat2) resolute; urgency=medium\n\n' "$version"
    printf '  * Retain the Pillow OpenJPEG decoder fix for OSV-2025-219.\n'
    printf '  * Backport the allocation failure checks from PDFium for CVE-2026-118345.\n\n'
    printf ' -- Convert-A-Tron <noreply@github.com>  Thu, 10 Dec 2026 00:00:00 +0000\n\n'
    cat debian/changelog
} > debian/changelog.cat
mv debian/changelog.cat debian/changelog
dpkg-buildpackage -B -Ppkg.openjpeg2.noapache -us -uc
install -m 644 ../libopenjp2-7_*+cat2_*.deb /out/libopenjp2-7.deb
install -m 644 debian/copyright debian/changelog /out/source/
