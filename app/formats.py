from __future__ import annotations

from dataclasses import dataclass

from .archive_formats import ARCHIVES
from .image_formats import ADVANCED_IMAGES
from .media_formats import AUDIO_OUTPUTS, MEDIA, SAME_CONTAINER, VIDEO_OUTPUTS
from .office_formats import OFFICE_FORMATS


@dataclass(frozen=True)
class FormatSpec:
    slug: str
    label: str
    category: str
    description: str
    extensions: tuple[str, ...]
    outputs: tuple[str, ...]

    @property
    def accept(self) -> str:
        return ",".join(f".{extension}" for extension in self.extensions)


OUTPUT_LABELS = {
    **{kind: spec.label for kind, spec in ADVANCED_IMAGES.items()},
    "jpg": "JPG",
    "png": "PNG",
    "webp": "WebP",
    "bmp": "BMP",
    "gif": "GIF",
    "tiff": "TIFF",
    "heic": "HEIC",
    **{kind: profile.label for kind, profile in MEDIA.items()},
    "pdf": "PDF",
    **{kind: spec.label for kind, spec in ARCHIVES.items()},
    **{kind: kind.upper() for kind in OFFICE_FORMATS},
}

IMAGE_OUTPUTS = (
    "jpg",
    "png",
    "webp",
    "bmp",
    "gif",
    "tiff",
    "heic",
    *ADVANCED_IMAGES,
)

def _image(
    slug: str,
    label: str,
    description: str,
    extensions: tuple[str, ...] | None = None,
) -> FormatSpec:
    return FormatSpec(
        slug=slug,
        label=label,
        category="Images",
        description=description,
        extensions=extensions or (slug,),
        outputs=tuple(output for output in IMAGE_OUTPUTS if output != slug or slug == "tiff"),
    )


def _media(slug: str) -> FormatSpec:
    profile = MEDIA[slug]
    available = (*AUDIO_OUTPUTS, *VIDEO_OUTPUTS) if profile.video else AUDIO_OUTPUTS
    description = ("Convert video or extract its audio." if profile.video else "Convert audio to a supported format.")
    return FormatSpec(
        slug, profile.label, "Video" if profile.video else "Audio", description, (slug, *profile.aliases),
        tuple(output for output in available if output != slug or slug in SAME_CONTAINER),
    )


FORMAT_SPECS = (
    _image(
        "jpg",
        "JPG / JPEG",
        "Convert a JPEG photo into another common image format.",
        ("jpg", "jpeg"),
    ),
    _image(
        "png",
        "PNG",
        "Convert a PNG image or APNG animation.",
        ("png", "apng"),
    ),
    _image(
        "webp",
        "WebP",
        "Turn a WebP image into a widely compatible image file.",
    ),
    _image(
        "bmp",
        "BMP",
        "Convert an uncompressed bitmap into a more practical format.",
    ),
    _image(
        "gif",
        "GIF",
        "Convert a GIF image into another supported image format.",
    ),
    _image(
        "tiff",
        "TIFF",
        "Convert a TIFF scan or image into a common image format.",
        ("tif", "tiff"),
    ),
    _image(
        "heic",
        "HEIC / HEIF",
        "Convert an iPhone or iPad photo into a widely compatible image format.",
        ("heic", "heif", "hif"),
    ),

    *(_image(kind, info.label, f"Convert a {info.label} image to another supported format.",
             info.extensions) for kind, info in ADVANCED_IMAGES.items()),

    *(_media(slug) for slug in MEDIA),

    *(FormatSpec(
        slug=kind,
        label=kind.upper(),
        category="Documents",
        description=f"Convert {spec.description} files to another editable format or PDF.",
        extensions=(kind,),
        outputs=("pdf", *(other for other, target in OFFICE_FORMATS.items()
                          if other != kind and spec.family == target.family)),
    ) for kind, spec in OFFICE_FORMATS.items()),

    *(FormatSpec(kind, spec.label, "Archives",
                 "Recompress a single byte stream." if spec.stream else "Repack files and directories into another archive.",
                 (kind, spec.suffix) if kind != spec.suffix else (kind,),
                 tuple(other for other, target in ARCHIVES.items() if other != kind and target.stream == spec.stream))
      for kind, spec in ARCHIVES.items()),
)


FORMATS = {
    spec.slug: spec
    for spec in FORMAT_SPECS
}

INPUT_FORMATS = {
    extension: spec
    for spec in FORMAT_SPECS
    for extension in spec.extensions
}

OUTPUT_ALIASES = {"jpeg": "jpg", "tif": "tiff", "targa": "tga",
                  **{spec.suffix: kind for kind, spec in ARCHIVES.items() if spec.suffix != kind}}


def conversion_for(extension: str, output: str) -> tuple[FormatSpec, str]:
    spec = INPUT_FORMATS.get(extension)
    output = output.strip().lower().removeprefix(".")
    output = OUTPUT_ALIASES.get(output, output)
    if spec is None or output not in spec.outputs:
        raise ValueError("Unsupported input and output format combination")
    return spec, output

CATEGORIES = tuple(
    dict.fromkeys(
        spec.category
        for spec in FORMAT_SPECS
    )
)
