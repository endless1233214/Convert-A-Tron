"""Container profiles supported by the media conversion graph."""
from dataclasses import dataclass


@dataclass(frozen=True)
class MediaFormat:
    label: str
    mime: str
    demuxer: str
    muxer: str
    audio: tuple[str, ...]
    video: tuple[str, ...] = ()
    aliases: tuple[str, ...] = ()


# The first codec in each tuple is the established or qualified default.
MEDIA = {
    "mp3": MediaFormat("MP3", "audio/mpeg", "mp3", "mp3", ("mp3",)),
    "wav": MediaFormat("WAV", "audio/wav", "wav", "wav", ("pcm",)),
    "flac": MediaFormat("FLAC", "audio/flac", "flac", "flac", ("flac",)),
    "ogg": MediaFormat("Ogg Audio", "audio/ogg", "ogg", "ogg", ("vorbis", "opus"), aliases=("oga", "opus")),
    "m4a": MediaFormat("M4A", "audio/mp4", "mov", "ipod", ("aac", "alac")),
    "aac": MediaFormat("AAC", "audio/aac", "aac", "adts", ("aac",)),
    "aiff": MediaFormat("AIFF", "audio/aiff", "aiff", "aiff", ("pcm",), aliases=("aif", "aifc")),
    "ac3": MediaFormat("AC-3", "audio/ac3", "ac3", "ac3", ("ac3",)),
    "wma": MediaFormat("WMA (ASF Audio)", "audio/x-ms-wma", "asf", "asf", ("wmav2",)),
    "mp4": MediaFormat("MP4", "video/mp4", "mov", "mp4", ("aac",), ("h264", "av1")),
    "mkv": MediaFormat("MKV", "video/x-matroska", "matroska", "matroska", ("aac",), ("h264", "vp9", "av1")),
    "mov": MediaFormat("MOV", "video/quicktime", "mov", "mov", ("aac",), ("h264",)),
    "webm": MediaFormat("WebM", "video/webm", "matroska", "webm", ("opus",), ("vp9", "av1")),
    "avi": MediaFormat("AVI", "video/x-msvideo", "avi", "avi", ("mp3",), ("mpeg4",)),
    "mpeg": MediaFormat("MPEG Program Stream", "video/mpeg", "mpeg", "vob", ("mp2",), ("mpeg2video",), ("mpg", "vob")),
    "ts": MediaFormat("MPEG Transport Stream", "video/mp2t", "mpegts", "mpegts", ("aac",), ("h264",), ("mts", "m2ts")),
    "3gp": MediaFormat("3GP", "video/3gpp", "mov", "3gp", ("aac",), ("h264",), ("3gpp",)),
    "flv": MediaFormat("FLV", "video/x-flv", "flv", "flv", ("aac",), ("h264",)),
    "asf": MediaFormat("ASF / WMV", "video/x-ms-asf", "asf", "asf", ("wmav2",), ("wmv2",), ("wmv",)),
}
AUDIO_OUTPUTS = tuple(kind for kind, profile in MEDIA.items() if not profile.video)
VIDEO_OUTPUTS = tuple(kind for kind, profile in MEDIA.items() if profile.video)
SAME_CONTAINER = {"ogg", "m4a"}

AUDIO_ENCODERS = {
    "mp3": "libmp3lame", "vorbis": "libvorbis", "opus": "libopus",
    **{kind: kind for kind in ("flac", "aac", "alac", "ac3", "wmav2", "mp2")},
}
VIDEO_ENCODERS = {
    "h264": "libx264", "vp9": "libvpx-vp9", "av1": "libaom-av1",
    **{kind: kind for kind in ("mpeg4", "mpeg2video", "wmv2")},
}
LOSSLESS_AUDIO = {"pcm", "flac", "alac"}
