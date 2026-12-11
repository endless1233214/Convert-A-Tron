"""Inventory wheel ELF objects and engine/library provenance inside the exact image."""
import ctypes
import hashlib
import json
import os
import platform
import pyexpat
import re
import subprocess
import sys
from importlib.metadata import distribution, distributions
from pathlib import Path

from PIL import features
from pillow_heif import libheif_info


def command(*args):
    return subprocess.check_output(args, text=True)


def identity(path):
    path = path.resolve(strict=True)
    with path.open("rb") as data:
        return {"path": str(path), "sha256": hashlib.file_digest(data, "sha256").hexdigest()}


def linkage(path):
    output = command("ldd", str(path))
    if "not found" in output:
        raise ValueError(f"Missing shared library for {path}")
    return {name: identity(Path(alias)) for name, alias in re.findall(r"(\S+)\s+=>\s+(/[^\s]+)", output)}


def distro_ownership(libraries):
    found = {}
    for path in sorted(libraries):
        original = str(Path(path))
        package = ""
        for name in (original, original.removeprefix("/usr")):
            owner = subprocess.run(["dpkg-query", "-S", name], capture_output=True, text=True)
            if owner.returncode == 0:
                package = owner.stdout.split(": ", 1)[0]
                break
        if package:
            found[path] = {"package": package, "version": command("dpkg-query", "-W", "-f=${Version}", package)}
    return found


def bundled_lib(wheels, name):
    items = [entry for wheel in wheels.values() for entry in wheel["objects"]
             if re.fullmatch(rf"{name}(?:-[a-f0-9]+)?\.so(?:\..+)?", Path(entry["wheel_path"]).name)]
    if len(items) != 1:
        raise ValueError(f"Expected exactly one bundled {name} object")
    return items[0]


def exported_string(artifact, symbol, *args):
    fn = getattr(ctypes.CDLL(artifact["path"]), symbol)
    fn.restype = ctypes.c_char_p
    fn.argtypes = [ctypes.c_void_p] if args else []
    return fn(*args).decode("ascii")


def wheel_objects(package):
    wheel = distribution(package)
    objects = []
    for file in wheel.files:
        if not re.search(r"\.so(?:\.|$)", file.name):
            continue
        item = identity(Path(wheel.locate_file(file)))
        item["wheel_path"] = str(wheel.locate_file(file))
        item["linked"] = linkage(Path(item["path"]))
        objects.append(item)
    return {"version": wheel.version, "objects": objects}


def pillow_build_sboms():
    wheel = distribution("Pillow")
    sboms = {}
    for file in wheel.files:
        if file.parent.name == "sboms" and file.suffix == ".json":
            path = Path(wheel.locate_file(file))
            sboms[file.name] = {"artifact": identity(path), "document": json.loads(path.read_text())}
    return sboms


def main():
    wheels = {name: wheel_objects(name) for name in ("Pillow", "pillow-heif", "PyYAML", "pydantic-core",
                                                      "uvloop", "httptools", "websockets", "watchfiles")}
    heif = libheif_info()
    feature = {name: features.version(name) for name in features.get_supported()}
    sboms = pillow_build_sboms()
    pillow_sbom = sboms[f'pillow-{wheels["Pillow"]["version"]}.cdx.json']["document"]
    build_versions = {item["name"]: item.get("version") for item in pillow_sbom["components"]}
    lcms_version = build_versions["Little CMS 2"]
    if lcms_version != feature["littlecms2"] and not lcms_version.startswith(feature["littlecms2"] + "."):
        raise ValueError("Little CMS build and runtime versions disagree")
    rules = (
        ("libheif", "libheif", "struktur", "libheif", heif["libheif"]),
        ("libde265", "libde265", "struktur", "libde265", heif["decoders"]["libde265"]),
        ("x265", "libx265", "multicoreware", "x265", heif["encoders"]["x265"]),
        ("libavif", "libavif", "aomedia", "libavif", feature["avif"]),
        ("libwebp", "libwebp", "google", "libwebp", feature["webp"]),
        ("libjpeg-turbo", "libjpeg", "libjpeg-turbo", "libjpeg-turbo", feature["libjpeg_turbo"]),
        ("littlecms", "liblcms2", "littlecms", "little_cms", lcms_version),
        ("libtiff", "libtiff", "libtiff", "libtiff", feature["libtiff"]),
        ("libxcb", "libxcb", "x", "libxcb", build_versions["libxcb"]),
    )
    components = [{"name": name, "vendor": vendor, "product": product, "version_reported": version,
                   "artifact": bundled_lib(wheels, lib), "linkage": "bundled-shared-elf"}
                  for name, lib, vendor, product, version in rules]
    for name, lib, vendor, symbol, args in (
        ("xz", "liblzma", "tukaani", "lzma_version_string", ()),
        ("zstandard", "libzstd", "facebook", "ZSTD_versionString", ()),
        ("harfbuzz", "libharfbuzz", "harfbuzz", "hb_version_string", ()),
    ):
        artifact = bundled_lib(wheels, lib)
        components.append({"name": name, "vendor": vendor, "product": name,
                           "version_reported": exported_string(artifact, symbol, *args),
                           "artifact": artifact, "linkage": "bundled-shared-elf"})

    brotli = bundled_lib(wheels, "libbrotlidec")
    brotli_version = ctypes.CDLL(brotli["path"]).BrotliDecoderVersion
    brotli_version.argtypes = []
    brotli_version.restype = ctypes.c_uint32
    version = brotli_version()
    common = bundled_lib(wheels, "libbrotlicommon")
    freetype = bundled_lib(wheels, "libfreetype")
    png = bundled_lib(wheels, "libpng16")
    ft_extension, = (item for item in wheels["Pillow"]["objects"] if Path(item["wheel_path"]).name.startswith("_imagingft."))
    if (feature["freetype2"] != "2.15.0" or not Path(freetype["path"]).is_relative_to("/opt/parser-libs/lib")
            or freetype["path"] not in {item["path"] for item in ft_extension["linked"].values()}):
        raise ValueError("Unexpected Pillow FreeType runtime")
    source = Path("/opt/parser-libs/share/freetype-source")
    ft_provenance = {file.name: identity(file) for file in sorted(source.iterdir())}
    if (ft_provenance["freetype-2.15.0.tar.xz"]["sha256"] != "93cd47eb719c325107f2d3cf087d06299e944c3b48a40b55537302304dea1dd5"
            or "VALIDSIG E30674707856409FF1948010BE6C3AAC63AD8E3F " not in (source / "signature.status").read_text()):
        raise ValueError("Missing authenticated FreeType source evidence")
    components.append({"name": "freetype", "vendor": "freetype", "product": "freetype",
                       "version_reported": feature["freetype2"], "artifact": freetype, "linkage": "signed-source"})
    brotli_paths = {brotli["path"], common["path"]}
    brotli_owners = distro_ownership(brotli_paths)
    linked_freetype = {item["path"] for item in freetype["linked"].values()}
    if not brotli_paths <= linked_freetype or set(brotli_owners) != brotli_paths:
        raise ValueError("Pillow FreeType does not load both Ubuntu Brotli libraries")
    for item in brotli_owners.values():
        if item["package"].split(":")[0] != "libbrotli1":
            raise ValueError("Unexpected package owns a Brotli library")
        subprocess.run(["dpkg", "--compare-versions", item["version"], "ge", "1.2.0-3ubuntu0.1"], check=True)
    brotli_evidence = {"api_version": f"{version >> 24}.{(version >> 12) & 0xfff}.{version & 0xfff}",
                       "decoder": brotli, "common": common, "distribution_packages": brotli_owners}
    png_owner = distro_ownership({png["path"]})[png["path"]]
    if png["path"] not in linked_freetype or png_owner["package"].split(":")[0] != "libpng16-16t64":
        raise ValueError("Pillow FreeType does not load the Ubuntu libpng")
    subprocess.run(["dpkg", "--compare-versions", png_owner["version"], "ge", "1.6.57-1ubuntu0.1"], check=True)
    png_evidence = {"artifact": png, "package": png_owner, "api_version": exported_string(png, "png_get_libpng_ver", None)}
    openjpeg = bundled_lib(wheels, "libopenjp2")
    imaging, = (item for item in wheels["Pillow"]["objects"] if Path(item["wheel_path"]).name.startswith("_imaging."))
    openjpeg_alias = Path(openjpeg["wheel_path"]).name
    if imaging["linked"].get(openjpeg_alias) != {key: openjpeg[key] for key in ("path", "sha256")}:
        raise ValueError("Pillow JPEG 2000 does not load the verified OpenJPEG")
    openjpeg_version = exported_string(openjpeg, "opj_version")
    if openjpeg_version != feature["jpg_2000"]:
        raise ValueError("Pillow JPEG 2000 feature and runtime versions disagree")
    expat_consumer = Path(getattr(pyexpat, "__file__", sys.executable))
    expat = linkage(expat_consumer)["libexpat.so.1"]
    parser_owners = distro_ownership({openjpeg["path"], expat["path"]})
    for artifact, package in ((openjpeg, "libopenjp2-7"), (expat, "libexpat1")):
        if parser_owners[artifact["path"]]["package"].split(":")[0] != package:
            raise ValueError(f"Unexpected package owns {artifact['path']}")
    openjpeg_source = Path("/opt/parser-libs/share/openjpeg-source")
    openjpeg_evidence = {"artifact": openjpeg, "package": parser_owners[openjpeg["path"]], "api_version": openjpeg_version,
                         "source": {file.name: identity(file) for file in sorted(openjpeg_source.iterdir())}}
    expat_evidence = {"artifact": expat, "package": parser_owners[expat["path"]],
                      "api_version": pyexpat.EXPAT_VERSION, "consumer": identity(expat_consumer)}
    mapped = {fields[5] for line in Path("/proc/self/maps").read_text().splitlines()
              if len(fields := line.split(maxsplit=5)) == 6 and fields[5].startswith("/")}
    parser_mappings = {freetype["path"], png["path"], openjpeg["path"], expat["path"]} | brotli_paths
    if not parser_mappings <= mapped:
        raise ValueError("Loaded parser mappings do not match the verified library files")

    avif = bundled_lib(wheels, "libavif")
    codec_versions = ctypes.CDLL(avif["path"]).avifCodecVersions
    codec_versions.argtypes = [ctypes.POINTER(ctypes.c_char)]
    codec_versions.restype = None
    buffer = ctypes.create_string_buffer(256)  # Declared size in the libavif API.
    codec_versions(buffer)
    backends = buffer.value.decode("ascii")
    avif_vendors = {"aom": ("aomedia", "libaom"), "dav1d": ("videolan", "dav1d"),
                    "rav1e": ("xiph", "rav1e"), "svt": ("aomedia", "svt-av1")}
    for backend, version in re.findall(r"(\S+)\s+\[[^]]+\]:(\S+)", backends):
        vendor, product = avif_vendors[backend]
        components.append({"name": backend, "vendor": vendor, "product": product, "version_reported": version,
                           "artifact": avif, "linkage": "libavif-codec-version-api"})
    if not {"aom", "dav1d"} <= {component["name"] for component in components}:
        raise ValueError("AVIF backend evidence is incomplete")
    if version := feature.get("zlib_ng"):
        imaging, = (item for item in wheels["Pillow"]["objects"]
                    if Path(item["path"]).name.startswith("_imaging."))
        components.append({"name": "zlib-ng", "vendor": "zlib-ng", "product": "zlib-ng", "version_reported": version,
                           "artifact": imaging, "linkage": "Pillow-compiled-feature"})

    poppler_commands = ("/usr/bin/pdftoppm", "/usr/bin/pdfsig", "/usr/lib/libreoffice/program/xpdfimport")
    base_engines = ("/opt/ffmpeg/bin/ffmpeg", "/opt/ffmpeg/bin/ffprobe",
                 "/usr/lib/libreoffice/program/soffice.bin", "/usr/lib/libreoffice/program/libmergedlo.so",
                 "/usr/lib/libreoffice/program/libpdfimportlo.so", "/usr/lib/libreoffice/program/libpdfiumlo.so",
                 "/usr/lib/libreoffice/program/libpdffilterlo.so")
    pdf_profile = os.environ["CANDIDATE_PDF_PROFILE"]
    if pdf_profile not in {"restricted", "full"}:
        raise ValueError("Unknown PDF evidence profile")
    if pdf_profile == "restricted":
        library_paths = sorted(path for path in Path("/usr/lib").glob("*/libpoppler*.so*") if path.exists() or path.is_symlink())
        if library_paths or any(os.path.lexists(command) for command in poppler_commands):
            raise ValueError("Restricted image contains a Poppler library or command")
    engines = {}
    for name in base_engines + (poppler_commands if pdf_profile == "full" else ()):
        path = Path(name).resolve(strict=True)
        engines[name] = identity(path) | {"linked": linkage(path)}
    pdfium_library = "/usr/lib/libreoffice/program/libpdfiumlo.so"
    pdfium = engines[pdfium_library]
    office_source = Path("/opt/parser-libs/share/libreoffice-source")
    expected_pdfium, expected_path = (office_source / "runtime.sha256").read_text().split()
    if expected_path != pdfium_library or expected_pdfium != pdfium["sha256"]:
        raise ValueError("The installed PDFium ELF differs from the linked, rebuilt ELF")
    pdfium_paths = {str(path) for base in (Path("/usr/lib"), Path("/opt"))
                    for path in base.rglob("libpdfium*.so*") if path.is_file() or path.is_symlink()}
    if pdfium_paths != {pdfium_library}:
        raise ValueError(f"Unexpected PDFium library paths: {sorted(pdfium_paths)}")
    if pdfium["linked"]["libopenjp2.so.7"] != {key: openjpeg[key] for key in ("path", "sha256")}:
        raise ValueError("LibreOffice PDFium does not use the verified OpenJPEG")
    ctypes.CDLL(pdfium_library)
    if pdfium_library not in {line.split(maxsplit=5)[-1] for line in Path("/proc/self/maps").read_text().splitlines()}:
        raise ValueError("The verified PDFium ELF was not mapped")
    pdfium_evidence = {
        "artifact": pdfium,
        "version": (office_source / "pdfium-version").read_text().strip(),
        "security_fixes": dict(line.split() for line in (office_source / "upstream-fixes.tsv").read_text().splitlines()),
        "source": {file.relative_to(office_source).as_posix(): identity(file)
                   for file in sorted(office_source.rglob("*")) if file.is_file()},
    }
    components.append({"name": "pdfium", "vendor": "chromium", "product": "pdfium",
                       "version_reported": pdfium_evidence["version"],
                       "artifact": pdfium, "linkage": "LibreOffice rebuilt AGG renderer"})

    binaries = command("dpkg-query", "-W", "-f=${db:Status-Abbrev}\t${binary:Package}\t${source:Package}\t${Version}\n")
    packages = [{"binary": binary, "source": source, "version": version}
                for row in binaries.splitlines() for status, binary, source, version in [row.split("\t")]
                if status.strip() == "ii"]
    resolved = {item["binary"].split(":")[0]: item["version"] for item in packages}
    floors = {"libssl3t64": "3.5.5-1ubuntu3.8", "libexpat1": "2.7.4-1ubuntu0.5",
              "libopenjp2-7": "2.5.4-1ubuntu0.2+cat2",
              "libxml2-16": "2.15.2+dfsg-0.1ubuntu0.3", "libaom3": "3.13.1-2ubuntu0.1"}
    for pkg in packages:
        floor = {"util-linux": "2.41.3-3ubuntu2.4", "perl": "5.40.1-7ubuntu0.5"}.get(pkg["source"])
        if floor and pdf_profile == "restricted":
            subprocess.run(["dpkg", "--compare-versions", pkg["version"], "ge", floor], check=True)
    for package, floor in floors.items():
        subprocess.run(["dpkg", "--compare-versions", resolved[package], "ge", floor], check=True)

    python = sorted([{"name": re.sub(r"[-_.]+", "-", item.metadata["Name"]).lower(), "version": item.version}
                     for item in distributions()], key=lambda item: item["name"])
    system_paths = {item["path"] for target in list(engines.values()) +
                    [obj for wheel in wheels.values() for obj in wheel["objects"]]
                    for item in target["linked"].values() if item["path"].startswith(("/usr/lib/", "/lib/"))}
    print(json.dumps({"revision": os.environ["CANDIDATE_REVISION"], "manifest": os.environ["CANDIDATE_MANIFEST"],
                      "config": os.environ["CANDIDATE_CONFIG"], "machine": platform.machine(), "python": python,
                      "python_compatibility": Path("/opt/venv/dependency-check.txt").read_text().strip(),
                      "os_packages": packages, "engine_paths": engines, "system_linkage": distro_ownership(system_paths),
                      "wheel_objects": wheels, "pillow_features": feature, "pillow_build_sboms": sboms,
                      "heif": heif, "avif_backends": backends, "brotli": brotli_evidence,
                      "png": png_evidence, "freetype_source": ft_provenance, "pdf_profile": pdf_profile,
                      "openjpeg": openjpeg_evidence, "expat": expat_evidence, "pdfium": pdfium_evidence,
                      "parser_mappings": sorted(parser_mappings),
                      "native_components": components}, indent=2))


if __name__ == "__main__":
    main()
