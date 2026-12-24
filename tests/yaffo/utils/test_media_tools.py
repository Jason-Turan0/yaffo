"""How ExifTool and ffmpeg are run: the command lines, and what a failure turns into.
Finding the ExifTool program is tested in test_exiftool_assets.py."""
import subprocess
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from yaffo.lib.common import DATA_DIR
from yaffo.lib.media.exiftool import ExifTool
from yaffo.lib.media.ffmpeg import Ffmpeg

pytestmark = pytest.mark.unit

EXIFTOOL = ExifTool(DATA_DIR.assets)
PHOTO = Path("/test/photo.jpg")
VIDEO = Path("/library/clip.mov")


@pytest.fixture
def exiftool(tmp_path) -> ExifTool:
    """An installed ExifTool whose program does nothing: tests stub the run."""
    program = tmp_path / "Image-ExifTool-13.59" / "src" / "exiftool"
    program.parent.mkdir(parents=True)
    program.touch()
    with patch("yaffo.lib.media.exiftool.IS_WINDOWS_64", False), \
         patch("yaffo.lib.media.exiftool.IS_WINDOWS_32", False):
        yield ExifTool(tmp_path)


@pytest.fixture
def ffmpeg(tmp_path) -> Ffmpeg:
    (tmp_path / "ffmpeg").touch()
    with patch("yaffo.lib.media.ffmpeg.IS_WINDOWS_64", False), \
         patch("yaffo.lib.media.ffmpeg.IS_WINDOWS_32", False):
        yield Ffmpeg(tmp_path)


def _exiftool_runs(**result):
    return patch("yaffo.lib.media.exiftool.subprocess.run", return_value=Mock(**result))


class TestExifTool:
    def test_read_returns_the_files_metadata(self, exiftool):
        with _exiftool_runs(returncode=0, stdout='[{"Make": "Canon", "Model": "EOS 5D"}]') as run:
            assert exiftool.read(PHOTO) == {"Make": "Canon", "Model": "EOS 5D"}
        assert run.call_args[0][0] == [str(exiftool.path), "-json", "-G", "-n", str(PHOTO)]

    def test_read_is_none_when_exiftool_fails(self, exiftool):
        with _exiftool_runs(returncode=1, stdout=""):
            assert exiftool.read(PHOTO) is None

    def test_read_tags_asks_for_only_those_tags(self, exiftool):
        with _exiftool_runs(stdout='[{"Subject": ["beach"]}]') as run:
            assert exiftool.read_tags(PHOTO, ["XMP:Subject"], timeout=3) == {"Subject": ["beach"]}
        assert run.call_args[0][0][1:] == ["-json", "-XMP:Subject", str(PHOTO)]
        assert run.call_args[1]["timeout"] == 3 and run.call_args[1]["check"] is True

    def test_write_passes_a_failure_on(self, exiftool):
        error = subprocess.CalledProcessError(1, "exiftool", stderr="bad file")
        with patch("yaffo.lib.media.exiftool.subprocess.run", side_effect=error) as run:
            with pytest.raises(subprocess.CalledProcessError):
                exiftool.write(["-XMP:Location=Paris", str(PHOTO)])
        assert run.call_args[0][0] == [str(exiftool.path), "-XMP:Location=Paris", str(PHOTO)]

    def test_not_installed(self, tmp_path):
        missing = ExifTool(tmp_path)
        assert missing.path is None and not missing.is_installed()
        assert missing.read(PHOTO) is None
        assert missing.read_batch([PHOTO]) == {PHOTO: None}
        with pytest.raises(FileNotFoundError, match="exiftool not available"):
            missing.read_tags(PHOTO, ["XMP:Subject"])
        with pytest.raises(FileNotFoundError, match="exiftool not available"):
            missing.write(["-version"])

    def test_a_download_that_finishes_later_is_noticed(self, tmp_path, exiftool):
        folder = tmp_path / "later"
        tool = ExifTool(folder)
        assert not tool.is_installed()
        folder.mkdir()
        (tmp_path / "Image-ExifTool-13.59").rename(folder / "Image-ExifTool-13.59")
        assert tool.is_installed()


class TestFfmpeg:
    def test_grabs_the_frame_at_the_offset(self, ffmpeg, tmp_path):
        out = tmp_path / "frame.png"

        def run(cmd, **kwargs):
            out.write_bytes(b"png")
            return Mock(returncode=0)

        with patch("yaffo.lib.media.ffmpeg.subprocess.run", side_effect=run) as ran:
            assert ffmpeg.grab_frame(VIDEO, 21, out) is True
        command = ran.call_args[0][0]
        assert command[0] == str(ffmpeg.path) and command[-1] == str(out)
        assert command[command.index("-ss") + 1] == "21.000"
        assert command[command.index("-i") + 1] == str(VIDEO)

    @pytest.mark.parametrize("outcome", [
        {"return_value": Mock(returncode=1, stderr=b"bad")},
        {"return_value": Mock(returncode=0, stderr=b"")},  # says it worked, but wrote nothing
        {"side_effect": subprocess.TimeoutExpired("ffmpeg", 60)},
        {"side_effect": OSError("not executable")},
    ])
    def test_a_failed_grab_is_false(self, ffmpeg, tmp_path, outcome):
        with patch("yaffo.lib.media.ffmpeg.subprocess.run", **outcome):
            assert ffmpeg.grab_frame(VIDEO, 1.0, tmp_path / "frame.jpg") is False

    def test_not_installed(self, tmp_path):
        missing = Ffmpeg(tmp_path)
        assert missing.path is None and not missing.is_installed()
        assert missing.grab_frame(VIDEO, 1.0, tmp_path / "frame.jpg") is False


class TestReadBatch:
    DATA = Path(__file__).parent / "test_data" / "jpg"

    def test_matches_the_single_file_read_for_good_bad_and_missing_files(self, tmp_path):
        """The bad files matter most: index_photo falls back to PIL when a file reads
        as None, so the batch must say None exactly when the single read does."""
        not_an_image = tmp_path / "text.jpg"
        not_an_image.write_text("not an image")
        empty = tmp_path / "empty.jpg"
        empty.touch()
        unicode_name = tmp_path / "Zoë's café 日本.jpg"
        unicode_name.write_bytes((self.DATA / "Canon_40D.jpg").read_bytes())
        paths = [
            self.DATA / "gps" / "DSCN0010.jpg", not_an_image, tmp_path / "missing.jpg",
            unicode_name, empty, *sorted((self.DATA / "invalid").glob("*.jpg"))[:4],
        ]

        batch = EXIFTOOL.read_batch(paths)

        def comparable(data):
            # Access time moves whenever a file is read, including by this test.
            return data and {k: v for k, v in data.items() if k != "File:FileAccessDate"}

        assert list(batch) == paths
        assert batch[paths[0]] and batch[unicode_name]
        assert batch[tmp_path / "missing.jpg"] is None
        for path in paths:
            assert comparable(batch[path]) == comparable(EXIFTOOL.read(path)), path

    def test_reads_good_files_with_a_single_process(self):
        paths = sorted((self.DATA / "gps").glob("DSCN0010*.jpg"))
        with patch("yaffo.lib.media.exiftool.subprocess.run", wraps=subprocess.run) as run:
            batch = EXIFTOOL.read_batch(paths)
        assert run.call_count == 1
        assert len(paths) > 1 and all(batch.values())

    def test_a_failed_batch_falls_back_to_reading_each_file(self):
        paths = sorted((self.DATA / "gps").glob("DSCN0010*.jpg"))
        with patch("yaffo.lib.media.exiftool.subprocess.run",
                   side_effect=subprocess.TimeoutExpired("exiftool", 30)), \
             patch.object(ExifTool, "read", lambda self, path: {"SourceFile": str(path)}):
            batch = EXIFTOOL.read_batch(paths)
        assert batch == {path: {"SourceFile": str(path)} for path in paths}
