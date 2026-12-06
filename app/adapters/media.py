from __future__ import annotations

from fractions import Fraction
from pathlib import Path

from .. import config
from ..media_formats import AUDIO_ENCODERS, LOSSLESS_AUDIO, MEDIA, VIDEO_ENCODERS
from ..media_options import CRF_ENCODERS, DEPTHS, MAX_VIDEO_PIXELS, MAX_VIDEO_SIDE, RESOLUTIONS
from ..queue_progress import MediaProgress
from .common import run
from .identification import SIGNATURE_BYTES, media_probe, media_signature, media_tracks, probe_media


def ebml_doc_type(head: bytes) -> str | None:
    def vint(offset: int, *, identifier: bool = False) -> tuple[int, int]:
        if offset >= len(head) or head[offset] == 0:
            raise ValueError("Invalid EBML integer")
        first = head[offset]
        length = 9 - first.bit_length()
        if offset + length > len(head):
            raise ValueError("Truncated EBML integer")
        raw = int.from_bytes(head[offset:offset + length], "big")
        return (raw if identifier else raw ^ (1 << (7 * length))), offset + length

    size, cursor = vint(4)
    end = cursor + size
    if end > len(head):
        return None
    while cursor < end:
        tag, cursor = vint(cursor, identifier=True)
        length, cursor = vint(cursor)
        if cursor + length > end:
            return None
        if tag == 0x4282:
            return {b"webm": "webm", b"matroska": "mkv"}.get(head[cursor:cursor + length])
        cursor += length
    return None


def sample_depth(stream: dict) -> int:
    return int(stream.get("bits_per_raw_sample", 0) or stream.get("bits_per_sample", 0) or 0)


def audio_plan(source: dict, codec: str, output: str, options: dict) -> tuple[list[str], dict]:
    expected = {}
    rate = options.get("sample_rate")
    if rate is None and codec in {"ac3", "mp2", "wmav2"}:
        allowed = {32000, 44100, 48000}
        if codec == "wmav2":
            allowed.add(22050)
        if int(source.get("sample_rate", 0)) not in allowed:
            rate = 48000
    if rate is not None:
        expected["sample_rate"] = str(rate)
    if codec == "opus":
        expected["sample_rate"] = "48000"
    channels = options.get("channels")
    if channels is None and codec in {"wmav2", "mp2"} and source.get("channels", 0) > 2:
        channels = 2
    if channels is not None:
        expected["channels"] = channels

    arguments = []
    if rate is not None:
        arguments.extend(("-ar", str(rate)))
    if channels is not None:
        arguments.extend(("-ac", str(channels)))
    if "audio_kbps" in options:
        arguments.extend(("-b:a", f"{options['audio_kbps']}k"))
    if "audio_quality" in options:
        arguments.extend(("-q:a", str(options["audio_quality"])))

    if codec in LOSSLESS_AUDIO:
        depth = options.get("sample_depth")
        floating = source.get("codec_name", "").startswith("pcm_f")
        if depth is None and floating:
            if codec != "pcm":
                raise ValueError("Select an integer sample depth to convert floating-point PCM")
            depth = sample_depth(source)
            if depth not in {32, 64}:
                raise ValueError("Unsupported floating-point PCM depth")
            encoder = f"pcm_f{depth}{'le' if output == 'wav' else 'be'}"
        else:
            if depth is None:
                original = sample_depth(source)
                depth = next((value for value in DEPTHS[codec] if value >= original), None)
                if depth is None:
                    raise ValueError("The lossless codec cannot preserve this input depth")
            if codec == "pcm":
                encoder = f"pcm_s{depth}{'le' if output == 'wav' else 'be'}"
            else:
                encoder = AUDIO_ENCODERS[codec]
                sample_format = "s16" if depth == 16 else "s32"
                if codec == "alac":
                    sample_format += "p"
                arguments.extend(("-sample_fmt", sample_format, "-bits_per_raw_sample", str(depth)))
        expected["depth"] = depth
        expected["channels"] = channels if channels is not None else source["channels"]
        expected["sample_rate"] = str(rate if rate is not None else source["sample_rate"])
    else:
        encoder = AUDIO_ENCODERS[codec]
    expected["codec_name"] = codec if codec != "pcm" else encoder
    return ["-c:a", encoder, *arguments], expected


def display_rotation(stream: dict) -> int:
    angle = next((entry["rotation"] for entry in stream.get("side_data_list", ()) if "rotation" in entry), 0)
    if angle % 90:
        raise ValueError("Only right-angle video rotation is supported")
    return int(angle) % 360


def video_geometry(stream: dict, options: dict) -> tuple[list[str], int, int]:
    width, height = stream["width"], stream["height"]
    if (not 0 < width <= MAX_VIDEO_SIDE or not 0 < height <= MAX_VIDEO_SIDE
            or width * height > MAX_VIDEO_PIXELS):
        raise ValueError("Video source dimensions exceed the supported bounds")
    sar = stream.get("sample_aspect_ratio", "1:1")
    ratio = Fraction(sar.replace(":", "/")) if sar not in {"N/A", "0:1", "0:0"} else Fraction(1)
    if display_rotation(stream) in {90, 270}:
        width, height = height, width
        ratio = 1 / ratio

    filters = []
    if "resolution" in options:
        canvas_width, canvas_height = RESOLUTIONS[options["resolution"]]
        if options.get("aspect") == "stretch":
            width, height = canvas_width, canvas_height
        else:
            display_ratio = Fraction(width, height) * ratio
            width = min(canvas_width, max(2, int(canvas_height * display_ratio) // 2 * 2))
            height = min(canvas_height, max(2, int(canvas_width / display_ratio) // 2 * 2))
        filters.extend((f"scale={width}:{height}:out_range=tv", "setsar=1"))
    else:
        canvas_width, canvas_height = width + width % 2, height + height % 2
        filters.append("scale=iw:ih:out_range=tv")
    if (width, height) != (canvas_width, canvas_height):
        filters.append(f"pad={canvas_width}:{canvas_height}:(ow-iw)/2:(oh-ih)/2")
    if "resolution" not in options and canvas_width * canvas_height > MAX_VIDEO_PIXELS:
        raise ValueError("Padded dimensions exceed the supported bounds")
    return filters, canvas_width, canvas_height


def video_plan(source: dict, codec: str, output: str, options: dict) -> tuple[list[str], dict]:
    if source.get("color_transfer") in {"smpte2084", "arib-std-b67"} or any(
        "DOVI" in part.get("side_data_type", "") for part in source.get("side_data_list", ())
    ):
        raise ValueError("HDR video is outside the supported encoding profiles")
    filters, width, height = video_geometry(source, options)
    expected = {"codec_name": codec, "width": width, "height": height, "pix_fmt": "yuv420p"}
    arguments = ["-c:v", VIDEO_ENCODERS[codec], "-pix_fmt", "yuv420p", "-color_range", "tv", "-threads:v", "2"]
    fps = options.get("fps")
    if fps is None and output in {"mpeg", "asf"}:
        fps = 25
    if fps:
        filters.append(f"fps={fps}")
        expected["avg_frame_rate"] = f"{fps}/1"
    arguments.extend(("-filter:v", ",".join(filters), "-fps_mode", "cfr" if fps or output == "avi" else "vfr"))
    if codec == "av1":
        arguments.extend(("-cpu-used", "6"))
    if "video_kbps" in options:
        arguments.extend(("-b:v", f"{options['video_kbps']}k"))
    elif "video_quality" in options or codec == "av1":
        quality = str(options.get("video_quality", 32))
        if codec in CRF_ENCODERS:
            arguments.extend(("-crf", quality))
            if codec in {"vp9", "av1"}:
                arguments.extend(("-b:v", "0"))
        else:
            arguments.extend(("-q:v", quality))
    return arguments, expected


def verify_output(path: Path, output: str, audio: dict | None, video: dict | None) -> None:
    with path.open("rb") as stream:
        match = media_signature(stream.read(SIGNATURE_BYTES))
    if match is None:
        raise ValueError("Missing output container signature")
    kind, demuxers = match
    probe = media_probe(path, demuxers)
    identified = probe_media(path, kind, demuxers, probe=probe)
    if identified["status"] != "identified" or identified["format"] != output:
        raise ValueError("Output container did not match the selected format")
    if len(probe["streams"]) != sum(stream is not None for stream in (audio, video)):
        raise ValueError("Output contains an unexpected number of streams")
    for stream_type, expected in (("audio", audio), ("video", video)):
        if expected is None:
            continue
        tracks = media_tracks(probe, stream_type)
        if len(tracks) != 1:
            raise ValueError("Output stream type did not match")
        stream = tracks[0]
        if any((sample_depth(stream) if key == "depth" else stream.get(key)) != value
               for key, value in expected.items()):
            raise ValueError("Output encoding did not match its profile")
        if stream_type == "video" and display_rotation(stream):
            raise ValueError("Output still has rotation metadata")


def convert(source: Path, destination: Path, input_format: str, output_format: str, *,
            options: dict, probe: dict, report_progress: bool = False) -> None:
    profile = MEDIA[output_format]
    audio_tracks, video_tracks = (media_tracks(probe, kind) for kind in ("audio", "video"))
    arguments = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-n", "-xerror",
                 "-protocol_whitelist", "file,pipe", "-f", MEDIA[input_format].demuxer,
                 "-max_streams", "32", "-probesize", str(2 * config.MIB), "-analyzeduration", "2000000",
                 "-max_alloc", str(128 * config.MIB), "-threads", "2", "-i", str(source),
                 "-map_metadata", "-1", "-map_metadata:s", "-1", "-map_chapters", "-1", "-sn", "-dn",
                 "-filter_threads", "1"]
    audio = video = None
    if profile.video:
        track = video_tracks[options.get("video_track", 0)]
        video_args, video = video_plan(track, options.get("video_codec", profile.video[0]), output_format, options)
        arguments.extend(("-map", f"0:{track['index']}", *video_args))
    if audio_tracks:
        track = audio_tracks[options.get("audio_track", 0)]
        audio_args, audio = audio_plan(track, options.get("audio_codec", profile.audio[0]), output_format, options)
        arguments.extend(("-map", f"0:{track['index']}", *audio_args))
    if output_format == "wav":
        arguments.extend(("-rf64", "auto"))
    if report_progress:
        arguments.extend(("-nostats", "-stats_period", "0.5", "-progress", "pipe:2"))
    command = [*arguments, "-f", profile.muxer, str(destination)]
    if report_progress:
        run(command, observe=MediaProgress(destination.parent))
    else:
        run(command)
    verify_output(destination, output_format, audio, video)
