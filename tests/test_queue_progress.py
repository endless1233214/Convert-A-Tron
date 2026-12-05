import os

import pytest

from app.queue_progress import FILE, MediaProgress, read_media_time


def test_progress_handles_pipe_fragments_and_discards_nonmonotonic_samples(tmp_path):
    feed = MediaProgress(tmp_path)
    feed(b"other=1\nout_time_us=35")
    feed(b"00000\nprogress=continue\n")
    assert (tmp_path / FILE).read_bytes() == b"3500"
    feed(b"out_time_us=-100\nout_time_us=2500000\n" + b"x" * 100)
    feed(b"out_time_us=9000000\nout_time_us=4500000\n")
    assert (tmp_path / FILE).read_bytes() == b"4500"


@pytest.mark.skipif(not hasattr(os, "O_NOFOLLOW"), reason="Linux descriptor checks")
def test_progress_snapshot_rejects_nonregular_and_oversized_objects(tmp_path):
    path = tmp_path / FILE
    other = tmp_path / "other"
    other.write_bytes(b"9000")
    path.symlink_to(other)
    assert read_media_time(tmp_path) is None
    path.unlink()
    os.mkfifo(path)
    assert read_media_time(tmp_path) is None
    path.unlink()
    path.write_bytes(b"9" * 30)
    assert read_media_time(tmp_path) is None
    path.write_bytes(b"3500")
    assert read_media_time(tmp_path) == 3500
