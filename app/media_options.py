"""Allowlisted per-file media settings and their public control definitions."""
from .media_formats import MEDIA


BASIC_RATES = (8000, 16000, 22050, 24000, 32000, 44100, 48000)
RATES = {
    "mp3": BASIC_RATES, "aac": (*BASIC_RATES, 96000),
    "vorbis": (*BASIC_RATES, 96000), "opus": (48000,),
    "ac3": (32000, 44100, 48000), "wmav2": (22050, 32000, 44100, 48000),
}
LOSSLESS_RATES = (*BASIC_RATES, 88200, 96000, 176400, 192000)
DEPTHS = {"pcm": (16, 24, 32), "flac": (16, 24), "alac": (16, 24)}
BITRATES = {
    "mp3": (64, 96, 128, 160, 192, 256, 320),
    "aac": (64, 96, 128, 160, 192, 256, 320),
    "vorbis": (64, 96, 128, 160, 192, 256),
    "opus": (32, 48, 64, 96, 128, 160, 192, 256),
    "ac3": (96, 128, 192, 256, 320, 384, 448, 640),
    "wmav2": (64, 96, 128, 160, 192),
}
RESOLUTIONS = {"480p": (854, 480), "720p": (1280, 720), "1080p": (1920, 1080), "2160p": (3840, 2160)}
FRAME_RATES = (24, 25, 30, 50, 60)
CRF_ENCODERS = {"h264", "vp9", "av1"}
MAX_VIDEO_SIDE = 8192
MAX_VIDEO_PIXELS = 3840 * 2160

LABELS = {
    "audio_codec": "Audio codec", "video_codec": "Video codec",
    "audio_kbps": "Audio bitrate (kbps)", "audio_quality": "Audio quality",
    "sample_rate": "Audio sample rate (Hz)", "channels": "Audio channels",
    "sample_depth": "Audio sample depth (bits)", "audio_track": "Audio track",
    "video_track": "Video track", "video_quality": "Video quality (lower is higher)",
    "video_kbps": "Video bitrate (kbps)", "resolution": "Resolution", "fps": "Frame rate",
    "aspect": "Aspect ratio",
}


def media_settings(destination: str, characteristics: dict | None = None, values: dict | None = None) -> dict:
    profile = MEDIA[destination]
    values = values or {}
    audio = values.get("audio_codec", profile.audio[0])
    video = values.get("video_codec", profile.video[0] if profile.video else None)
    fields = {}

    def choices(key, values):
        if values:
            fields[key] = {"label": LABELS[key], "choices": values}

    def number(key, minimum, maximum):
        fields[key] = {"label": LABELS[key], "min": minimum, "max": maximum}

    if characteristics is None or characteristics.get("has_audio"):
        tracks = (characteristics or {}).get("audio_codecs", ())
        if characteristics is None or tracks:
            choices("audio_track", list(range(32 if characteristics is None else len(tracks))))
    if profile.video:
        tracks = (characteristics or {}).get("video_codecs", ())
        if characteristics is None or tracks:
            choices("video_track", list(range(32 if characteristics is None else len(tracks))))
        if len(profile.video) > 1:
            choices("video_codec", profile.video)
        minimum, maximum = (1, 51) if video in CRF_ENCODERS else (2, 31)
        number("video_quality", minimum, maximum)
        number("video_kbps", 128, 20000)
        choices("resolution", list(RESOLUTIONS))
        choices("fps", FRAME_RATES)
        choices("aspect", ("fit", "stretch"))
    else:
        if len(profile.audio) > 1:
            choices("audio_codec", profile.audio)
        choices("sample_rate", RATES.get(audio, LOSSLESS_RATES))
        choices("channels", (1, 2))
        choices("sample_depth", DEPTHS.get(audio))
        choices("audio_kbps", BITRATES.get(audio))
        if audio in {"vorbis", "mp3"}:
            number("audio_quality", 1, 9)
    return fields


def media_option_names(destination: str) -> tuple[str, ...]:
    profile = MEDIA[destination]
    return tuple(dict.fromkeys(key for audio in profile.audio for key in
                              media_settings(destination, values={"audio_codec": audio})))


def validate_media_options(destination: str, options: dict, characteristics: dict) -> dict:
    profile = MEDIA[destination]
    for key, available in (("audio_codec", profile.audio), ("video_codec", profile.video)):
        if key in options and (type(options[key]) is not str or options[key] not in available):
            raise ValueError("Codec unavailable for this container")
    fields = media_settings(destination, characteristics, options)
    for key, value in options.items():
        field = fields.get(key)
        if field is None:
            raise ValueError(f"Option unavailable for this codec or file ({key})")
        if "choices" in field:
            if not any(type(value) is type(choice) and value == choice for choice in field["choices"]):
                raise ValueError(f"Invalid {key} option")
        elif type(value) is not int or not field["min"] <= value <= field["max"]:
            raise ValueError(f"Invalid {key} option")
    for quality, rate in (("audio_quality", "audio_kbps"), ("video_quality", "video_kbps")):
        if quality in options and rate in options:
            raise ValueError("Choose either quality or bitrate per stream")
    if "aspect" in options and "resolution" not in options:
        raise ValueError("Aspect handling requires a resolution")
    return options
