#!/bin/bash
# Rebuild LibreOffice's bundled PDFium library using the upstream gbuild target.
set -euo pipefail
export LC_ALL=C

version=26.8.3.1
release="$version-0ubuntu0.26.04.1~lo1"
prefix="libreoffice_$version"
ppa=https://ppa.launchpadcontent.net/libreoffice/ppa/ubuntu/pool/main/libr/libreoffice
scripts=/usr/local/src
jobs=${OFFICE_BUILD_JOBS:-4}
arch=$(dpkg --print-architecture)
case "$arch" in
    amd64) core_sha=f127d7dc37ea3ecd8b58195552f9b5f9becee555cb8651261b52e7491141117c ;;
    arm64) core_sha=54c6fce92c46dcd73d6f13407dbaf742e95e976ad44a78207f049b1aac727a23 ;;
    *) echo "Unsupported LibreOffice architecture: $arch" >&2; exit 1 ;;
esac

# Source and binary digests are from the authenticated LibreOffice Packaging
# PPA indexes. The PDFium input agrees with download.lst in that exact source.
download() {
    local url=$1 expected=$2 file=$3
    curl -fLsS --retry 3 --output "$file" "$url"
    printf '%s  %s\n' "$expected" "$file" | sha256sum -c -
}

core="libreoffice-core_${release}_$arch.deb"
download "$ppa/$core" "$core_sha" "$core"
download "$ppa/$prefix.orig.tar.xz" 83006a81376988d04a73eaa4dcf44f6f12774a81fd763726406a831905a9de28 "$prefix.orig.tar.xz"
download "$ppa/libreoffice_$release.debian.tar.xz" dd9051b2e8c26355e2f1aab20cde66556b38bd2293c55dd16eec9219869c7a26 "libreoffice_$release.debian.tar.xz"
download "$ppa/libreoffice_$release.dsc" d48bac12612052eea9c63cee35f46a11ea0c6fd5a8e206303d017b6493593d43 "libreoffice_$release.dsc"
mkdir tarballs libreoffice packaging
download https://dev-www.libreoffice.org/src/pdfium-8073.tar.bz2 a3624f6f0ac46a7e190969d405aa7a07dbc342baf69f81192487575bf64055a5 tarballs/pdfium-8073.tar.bz2
tar -xJf "$prefix.orig.tar.xz" --strip-components=1 -C libreoffice
tar -xJf "libreoffice_$release.debian.tar.xz" -C packaging
backport="$scripts/libreoffice-pdfium-agg.patch"
parser_backport="$scripts/libreoffice-pdfium-parser.patch"
printf '%s  %s\n' abcc6e84fc2dabfa45597555ca116c007ea756f1e2242a36994e9171f9047e8e "$backport" | sha256sum -c -
printf '%s  %s\n' 934983cd64dc693e10858674d68171f953605f22dd02a3998eb87d94db0b0a08 "$parser_backport" | sha256sum -c -

(
    cd libreoffice
    patch --batch --forward --fuzz=0 -p1 < ../packaging/debian/patches/pdfium-ports.diff
    patch --batch --forward --fuzz=0 -p1 < "$backport"
    patch --batch --forward --fuzz=0 -p1 < "$parser_backport"
    # Retain the linked AGG functions for inspection before stripping.
    export DEB_BUILD_MAINT_OPTIONS="hardening=+all optimize=-lto"
    eval "$(dpkg-buildflags --export=sh)"
    ./configure --enable-release-build --disable-gui --without-java --without-junit \
        --enable-python=no --without-help --without-fonts --without-myspell-dicts \
        --disable-odk --disable-cups --disable-dbus --disable-skia --disable-ldap \
        --disable-gpgmepp --disable-postgresql-sdbc --without-gssapi --disable-online-update --disable-fetch-external \
        --with-external-tar="$PWD/../tarballs" --with-system-zlib --with-system-abseil \
        --with-system-dragonbox --with-system-fast-float --with-system-openjpeg \
        --with-system-jpeg --with-system-icu --with-system-harfbuzz --with-system-graphite \
        --with-system-lcms2 --with-system-libpng --with-system-nss
    make -s -f Makefile.gbuild -j"$jobs" Library_pdfium
)

relative=usr/lib/libreoffice/program/libpdfiumlo.so
rebuilt=libreoffice/instdir/program/libpdfiumlo.so
test -f "$rebuilt"
dpkg-deb -R "$core" package
shipped="package/$relative"
test -f "$shipped" && test ! -L "$shipped"
evidence=/out/evidence
mkdir -p "$evidence"

# Preserve the package's exact-version dependency contract. Record its local
# modification explicitly and update dpkg's checksum for the replaced file.
sha256sum "$core" "$shipped" "$prefix.orig.tar.xz" "libreoffice_$release.debian.tar.xz" \
    "libreoffice_$release.dsc" tarballs/pdfium-8073.tar.bz2 "$backport" "$parser_backport" > "$evidence/inputs.sha256"
exports() {
    nm -D --defined-only "$1" | awk '$3 ~ /^(FPDF|FORM_|FSDK_)/ {print $3}' | sort -u
}
exports "$shipped" > "$evidence/upstream-api.txt"
exports "$rebuilt" > "$evidence/rebuilt-api.txt"
test -s "$evidence/upstream-api.txt"
comm -23 "$evidence/upstream-api.txt" "$evidence/rebuilt-api.txt" > "$evidence/missing-api.txt"
test ! -s "$evidence/missing-api.txt"

# Verify the exact patch in gbuild's compiled tree, then associate its object
# with the linked library. An immediate constant alone is insufficient because
# the unpatched bounding-box initialization also uses the same value.
pdfium_tree=libreoffice/workdir/UnpackedTarball/pdfium
agg_source=third_party/agg23/agg_rasterizer_scanline_aa
patch --batch --reverse --dry-run --fuzz=0 -p0 -d "$pdfium_tree" \
    -i "$PWD/libreoffice/external/pdfium/cve-2026-110155-agg.patch"
test "$(grep -Fc 'm_cur_cell.set(0x7FFFFFFF, 0x7FFFFFFF, 0, 0);' "$pdfium_tree/$agg_source.cpp")" -eq 2
sha256sum "$pdfium_tree/$agg_source.cpp" \
    "libreoffice/workdir/GenCxxObject/UnpackedTarball/pdfium/$agg_source.o" > "$evidence/compiled-agg.sha256"
reset_symbol=_ZN6pdfium3agg10outline_aa5resetEv
objdump -dl --disassemble="$reset_symbol" "$rebuilt" > "$evidence/agg-reset.txt"
grep -F "<$reset_symbol>:" "$evidence/agg-reset.txt"
grep -F 'agg_rasterizer_scanline_aa.cpp:' "$evidence/agg-reset.txt"
for patch_name in cve-2026-148027 cve-2026-147995 cve-2026-121113; do
    patch --batch --reverse --dry-run --fuzz=0 -p0 -d "$pdfium_tree" \
        -i "$PWD/libreoffice/external/pdfium/$patch_name.patch"
done
for parser_source in core/fxcodec/jpeg/libjpeg_scanline_decoder core/fpdfapi/parser/object_tree_traversal_util; do
    sha256sum "$pdfium_tree/$parser_source.cpp" "$pdfium_tree/$parser_source.h" \
        "libreoffice/workdir/GenCxxObject/UnpackedTarball/pdfium/$parser_source.o"
done > "$evidence/compiled-parsers.sha256"
readelf -d "$rebuilt" > "$evidence/linkage.txt"
grep -F '[libopenjp2.so.7]' "$evidence/linkage.txt"
readelf -n "$rebuilt" > "$evidence/build-id.txt"
dpkg-query -W -f='${binary:Package}\t${Version}\n' > "$evidence/build-packages.txt"
install -m 0644 "$rebuilt" "$shipped"
strip --strip-unneeded "$shipped"
build_id=$(awk '/Build ID:/ {print $3}' "$evidence/build-id.txt")
stripped_build_id=$(readelf -n "$shipped" | awk '/Build ID:/ {print $3}')
if [[ -z "$build_id" || "$build_id" != "$stripped_build_id" ]]; then
    echo 'Rebuilt PDFium Build ID was missing or changed during stripping' >&2
    exit 1
fi
test "$(sha256sum "$shipped" | cut -d ' ' -f 1)" != "$(awk 'NR == 2 {print $1}' "$evidence/inputs.sha256")"
(
    cd package
    awk -v replaced="$relative" '$2 != replaced' DEBIAN/md5sums > DEBIAN/md5sums.updated
    md5sum "$relative" >> DEBIAN/md5sums.updated
    mv DEBIAN/md5sums.updated DEBIAN/md5sums
    sha256sum "$relative" | sed 's@  usr/@  /usr/@' > "$evidence/runtime.sha256"
)
printf 'X-Convert-A-Tron-PDFium: CVE-2026-110155 CVE-2026-121113 CVE-2026-147995 CVE-2026-148027\n' >> package/DEBIAN/control
dpkg-deb --build --root-owner-group package /out/libreoffice-core.deb
sha256sum /out/libreoffice-core.deb > "$evidence/rebuilt-package.sha256"
printf '4:%s\n' "$release" > /out/version
printf '%s\n' '8073' > "$evidence/pdfium-version"
cat > "$evidence/upstream-fixes.tsv" <<'FIXES'
CVE-2026-110155	58e11305710a506ce3369581662eeb14440639cf
CVE-2026-121113	4150fb564e0d83109f33a06385d22bb13cc3cd97
CVE-2026-147995	1799c8d533c83a39ffb1af7a25e6a4463c685ed4
CVE-2026-148027	4f93283fe3564aa8e5ef77f1b98969b1d9e2e5ac
FIXES
install -m 0644 "$backport" "$parser_backport" "$0" "libreoffice_$release.dsc" \
    libreoffice/COPYING libreoffice/COPYING.LGPL libreoffice/COPYING.MPL "$evidence/"
mkdir "$evidence/pdfium-notices"
(
    cd libreoffice/workdir/UnpackedTarball/pdfium
    find . -type f \( -iname 'LICENSE*' -o -iname 'copying*' -o -name README.pdfium \) \
        -exec cp --parents --target-directory="$evidence/pdfium-notices" -- '{}' +
)
install -m 0644 "$scripts/libreoffice-ppa.asc" /out/ppa.asc
