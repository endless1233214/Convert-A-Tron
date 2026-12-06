"""Benign FFmpeg fixtures and independent output checks for both native paths."""
import json
import struct
from fractions import Fraction

from app.media_formats import AUDIO_ENCODERS, MEDIA, VIDEO_ENCODERS


def media_inputs(run, folder):
    wav = f"{folder}/sample.wav"
    for kind, profile in MEDIA.items():
        if kind == "wav":
            continue
        codec = profile.audio[0]
        audio_encoder = AUDIO_ENCODERS[codec] if codec != "pcm" else "pcm_s16be"
        command = ["ffmpeg", "-nostdin", "-v", "error", "-y"]
        if profile.video:
            command += ["-f", "lavfi", "-i", "color=blue:s=64x48:r=25:d=0.5"]
        command += ["-i", wav, "-c:a", audio_encoder]
        if codec in {"ac3", "mp2", "wmav2"}:
            command += ["-ar", "48000"]
        if profile.video:
            command += ["-shortest", "-c:v", VIDEO_ENCODERS[profile.video[0]], "-threads", "1"]
        run(*command, "-f", profile.muxer, f"{folder}/sample.{kind}")


def probe_output(run, path):
    return json.loads(run("ffprobe", "-v", "error", "-show_streams", "-show_format",
                          "-of", "json", str(path)))


def check_media_output(run, path, kind):
    probe = probe_output(run, path)
    profile = MEDIA[kind]
    expected_audio = {"wav": "pcm_s16le", "aiff": "pcm_s16be"}.get(kind, profile.audio[0])
    streams = probe["streams"]
    assert [row["codec_type"] for row in streams].count("audio") == 1, probe
    assert len(streams) == (2 if profile.video else 1), probe
    audio = next(row for row in streams if row["codec_type"] == "audio")
    assert audio["codec_name"] == expected_audio
    assert audio["channels"] == 1 and int(audio["sample_rate"]) >= 8000, audio
    if profile.video:
        video = next(row for row in streams if row["codec_type"] == "video")
        assert video["codec_name"] == profile.video[0], video
        assert (video["width"], video["height"]) == (64, 48), video
        assert 5 <= Fraction(video["avg_frame_rate"]) <= 60, video
    assert 0.15 <= float(probe["format"]["duration"]) <= 2.0, probe


def check_media_settings(run, save, convert, folder):
    def checked(source, output, options):
        raw = convert(source, output, options)
        name = f"checked-options.{output}"
        save(name, raw)
        path = f"{folder}/{name}"
        return path, probe_output(run, path)["streams"]

    # Nonzero low-order bits expose accidental reduction to 16-bit PCM.
    for depth in (24, 32):
        width = depth // 8
        scale = 1 << depth
        samples = b"".join(((i * 10000019) % scale - scale // 2).to_bytes(width, "little", signed=True)
                           for i in range(4800))
        fmt = struct.pack("<HHIIHH", 1, 2, 48000, 96000 * width, 2 * width, depth)
        raw = b"WAVEfmt " + struct.pack("<I", len(fmt)) + fmt + b"data" + struct.pack("<I", len(samples)) + samples
        save("precision.wav", b"RIFF" + struct.pack("<I", len(raw)) + raw)
        targets = ("aiff", "flac", "m4a") if depth == 24 else ("aiff",)
        for output in targets:
            options = {"sample_depth": depth}
            if output == "m4a":
                options["audio_codec"] = "alac"
            path, (stream,) = checked("precision.wav", output, options)
            codec = f"pcm_s{depth}le"
            result = run("ffmpeg", "-v", "error", "-i", path, "-c:a", codec, "-f", f"s{depth}le", "-")
            assert result == samples, (depth, output, stream)
            assert stream["channels"] == 2 and int(stream["sample_rate"]) == 48000
            probe = probe_output(run, path)
            assert abs(float(probe["format"]["duration"]) - 0.05) < 0.005

        if depth == 32:
            save("precision.aiff", convert("precision.wav", "aiff", {}))
            path, (stream,) = checked("precision.aiff", "wav", {})
            assert stream["codec_name"] == "pcm_s32le"
            assert run("ffmpeg", "-v", "error", "-i", path, "-f", "s32le", "-") == samples

    for depth in (32, 64):
        codec = f"pcm_f{depth}le"
        run("ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=997:sample_rate=48000:duration=0.2",
            "-af", "volume=0.123456789:precision=double", "-c:a", codec, f"{folder}/float.wav")
        path, (floating,) = checked("float.wav", "aiff", {})
        assert floating["codec_name"] == f"pcm_f{depth}be"
        args = ("-c:a", codec, "-f", f"f{depth}le", "-")
        assert run("ffmpeg", "-v", "error", "-i", path, *args) == run(
            "ffmpeg", "-v", "error", "-i", f"{folder}/float.wav", *args)

    _, (opus,) = checked("sample.ogg", "ogg", {"audio_codec": "opus", "audio_kbps": 64, "channels": 2})
    assert (opus["codec_name"], opus["channels"], opus["sample_rate"]) == ("opus", 2, "48000"), opus
    _, (audio,) = checked("sample.wav", "ac3", {"sample_rate": 32000, "channels": 2, "audio_kbps": 128})
    assert (audio["codec_name"], audio["channels"], audio["sample_rate"]) == ("ac3", 2, "32000")
    for target, codec in (("mp4", "av1"), ("mkv", "av1"), ("mkv", "vp9"), ("webm", "av1")):
        _, (video, audio) = checked("sample.mov", target, {"video_codec": codec, "fps": 24, "video_quality": 36})
        assert video["codec_name"] == codec and Fraction(video["avg_frame_rate"]) == 24
        assert audio["codec_name"] == MEDIA[target].audio[0]

    for index, (size, fps, rate) in enumerate((("65x49", 15, 44100), ("82x60", 20, 48000))):
        run("ffmpeg", "-v", "error", "-y", "-filter_threads", "1",
            "-f", "lavfi", "-i", f"testsrc=s={size}:r={fps}:d=1.2",
            "-f", "lavfi", "-i", f"sine=r={rate}:d=1.2",
            "-c:v", "libx264", "-pix_fmt", "yuv444p", "-threads:v", "1",
            "-c:a", "aac", "-threads:a", "1", f"{folder}/track-{index}.mp4")
    run("ffmpeg", "-v", "error", "-y", "-i", f"{folder}/track-0.mp4", "-i", f"{folder}/track-1.mp4",
        "-map", "0:v", "-map", "1:v", "-map", "0:a", "-map", "1:a", "-c", "copy", f"{folder}/tracks.mp4")
    _, (video, audio) = checked("tracks.mp4", "mkv", {})
    assert (video["width"], video["height"], audio["sample_rate"]) == (66, 50, "44100"), (video, audio)
    _, (video, audio) = checked("tracks.mp4", "mkv", {"video_track": 1, "audio_track": 1, "fps": 24})
    assert (video["width"], video["height"], audio["sample_rate"]) == (82, 60, "48000"), (video, audio)
    _, (video, _) = checked("tracks.mp4", "webm", {"resolution": "480p", "aspect": "fit", "fps": 24})
    assert (video["width"], video["height"]) == (854, 480)
    run("ffmpeg", "-v", "error", "-y", "-display_rotation", "90", "-i", f"{folder}/sample.mp4",
        "-map", "0:v:0", "-c", "copy", f"{folder}/rotated.mp4")
    _, (video,) = checked("rotated.mp4", "mkv", {})
    assert (video["width"], video["height"]) == (48, 64)

    run("ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=red:s=32x32",
        "-frames:v", "1", "-threads:v", "1", f"{folder}/cover.png")
    run("ffmpeg", "-v", "error", "-y", "-i", f"{folder}/sample.wav", "-i", f"{folder}/cover.png",
        "-map", "0:a", "-map", "1:v", "-c:a", "aac", "-c:v", "copy", "-disposition:v:0", "attached_pic",
        "-f", "mp4", f"{folder}/covered.m4a")
    cover = probe_output(run, f"{folder}/covered.m4a")["streams"]
    assert len(cover) == 2 and any(row["disposition"]["attached_pic"] for row in cover), cover
    _, (audio,) = checked("covered.m4a", "ogg", {})
    assert audio["codec_name"] == "vorbis"

    # Alter presentation timestamps to exercise variable-frame-rate retiming.
    run("ffmpeg", "-v", "error", "-y", "-filter_threads", "1", "-f", "lavfi", "-i",
        "testsrc2=s=320x180:r=25:d=12",
        "-vf", r"select=not(mod(n\,3))+not(mod(n\,5))", "-fps_mode", "vfr",
        "-c:v", "libx264", "-threads", "1", "-an", f"{folder}/variable.mp4")
    path, (stream,) = checked("variable.mp4", "mkv", {"video_codec": "av1", "video_kbps": 300})
    assert (stream["codec_name"], stream["width"], stream["height"]) == ("av1", 320, 180)
    pts = json.loads(run("ffprobe", "-v", "error", "-select_streams", "v", "-show_frames",
                         "-show_entries", "frame=pts_time", "-of", "json", path))["frames"]
    times = [Fraction(frame["pts_time"]) for frame in pts]
    assert len(times) > 100 and times[-1] > 11
    assert len({b - a for a, b in zip(times, times[1:])}) > 1
