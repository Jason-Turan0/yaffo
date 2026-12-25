"""download_assets repairs a partial install instead of skipping it."""
import io
import tarfile
import zipfile

import pytest

from yaffo.install import download_assets as assets
from yaffo.lib.search.search_model import SearchModel
from tests.yaffo.fakes import data_folder

pytestmark = pytest.mark.unit


def _zip(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return buffer.getvalue()


@pytest.fixture
def fetched(monkeypatch):
    """Record fetched URLs; `responses` maps a URL suffix to its bytes."""
    calls = []
    responses = {}

    def fetch(url):
        calls.append(url)
        for suffix, data in responses.items():
            if url.endswith(suffix):
                return data
        raise AssertionError(f"unexpected fetch {url}")

    monkeypatch.setattr(assets, "_fetch", fetch)
    return calls, responses


def test_insightface_restores_only_the_missing_model(tmp_path, monkeypatch, fetched):
    calls, responses = fetched
    model_dir = tmp_path / "models" / "insightface" / "models" / "buffalo_l"
    model_dir.mkdir(parents=True)
    (model_dir / "det_10g.onnx").write_bytes(b"existing det")
    (model_dir / "genderage.onnx").write_bytes(b"existing age")
    responses["buffalo_l.zip"] = _zip({
        "buffalo_l/det_10g.onnx": b"new det",
        "buffalo_l/w600k_r50.onnx": b"arcface",
        "buffalo_l/genderage.onnx": b"new age",
        "buffalo_l/2d106det.onnx": b"unused",
    })

    assets.download_insightface(data_folder(tmp_path))

    assert (model_dir / "w600k_r50.onnx").read_bytes() == b"arcface"
    assert (model_dir / "det_10g.onnx").read_bytes() == b"existing det"
    assert sorted(p.name for p in model_dir.iterdir()) == ["det_10g.onnx", "genderage.onnx", "w600k_r50.onnx"]

    calls.clear()
    assets.download_insightface(data_folder(tmp_path))
    assert calls == []


def test_insightface_fails_loudly_when_the_package_lacks_a_model(tmp_path, monkeypatch, fetched):
    _, responses = fetched
    responses["buffalo_l.zip"] = _zip({"buffalo_l/det_10g.onnx": b"det"})
    with pytest.raises(RuntimeError, match="w600k_r50.onnx"):
        assets.download_insightface(data_folder(tmp_path))


def test_interrupted_download_leaves_no_file_that_looks_installed(tmp_path, monkeypatch):
    def interrupted(src, dst):
        raise KeyboardInterrupt
    monkeypatch.setattr("yaffo.lib.files.os.replace", interrupted)
    with pytest.raises(KeyboardInterrupt):
        assets._save(tmp_path / "bin" / "ffmpeg", b"bin")

    assert list((tmp_path / "bin").iterdir()) == []  # so the next run downloads it again


def test_a_download_is_saved_with_its_mode_and_no_leftovers(tmp_path):
    target = tmp_path / "sub" / "ffmpeg"
    assets._save(target, b"bin", mode=0o755)
    assert target.read_bytes() == b"bin"
    assert target.stat().st_mode & 0o777 == 0o755
    assert list(target.parent.iterdir()) == [target]


def test_ffmpeg_restores_a_missing_license_without_refetching_the_binary(tmp_path, monkeypatch, fetched):
    calls, responses = fetched
    monkeypatch.setattr(assets.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(assets.platform, "machine", lambda: "arm64")
    (tmp_path / "ffmpeg").mkdir()
    (tmp_path / "ffmpeg" / "ffmpeg").write_bytes(b"binary")
    responses["darwin-arm64.LICENSE"] = b"GPL"

    assets.download_ffmpeg(data_folder(tmp_path))

    assert calls == [f"{assets.FFMPEG_BASE}/darwin-arm64.LICENSE"]
    assert (tmp_path / "ffmpeg" / "ffmpeg.LICENSE").read_bytes() == b"GPL"


def test_exiftool_source_without_its_library_is_reinstalled(tmp_path, monkeypatch, fetched):
    calls, responses = fetched
    monkeypatch.setattr(assets, "_latest_exiftool_version", lambda _assets, _pattern: "13.59")
    src = tmp_path / "Image-ExifTool-13.59" / "src"
    src.mkdir(parents=True)
    (src / "exiftool").write_text("#!/usr/bin/perl")

    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, data in {"Image-ExifTool-13.59/exiftool": b"#!/usr/bin/perl",
                           "Image-ExifTool-13.59/lib/Image/ExifTool.pm": b"package Image::ExifTool;",
                           "Image-ExifTool-13.59/README": b"readme"}.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    responses["Image-ExifTool-13.59.tar.gz/download"] = buffer.getvalue()

    assets._download_exiftool_source(tmp_path)

    assert (src / "lib" / "Image" / "ExifTool.pm").is_file()
    assert sorted(p.name for p in src.iterdir()) == ["exiftool", "lib"]

    calls.clear()
    assets._download_exiftool_source(tmp_path)
    assert calls == []


class _Response(io.BytesIO):
    def __init__(self, data: bytes, length: int) -> None:
        super().__init__(data)
        self.headers = {"Content-Length": str(length)}


def test_search_model_downloads_what_is_missing(tmp_path, monkeypatch):
    calls = []

    def fake_open(url):
        calls.append(url.removeprefix(f"{assets.SEARCH_BASE}/"))
        return _Response(b"data", 4)

    monkeypatch.setattr(assets, "_open", fake_open)
    folder = tmp_path / "models" / assets.SEARCH_FOLDER
    (folder / "visual").mkdir(parents=True)
    (folder / "visual" / "model.onnx").write_bytes(b"visual")
    old = tmp_path / "models" / "clip" / "visual"
    old.mkdir(parents=True)

    assets.download_search_model(data_folder(tmp_path))

    assert calls == ["textual/model.onnx", "textual/tokenizer.json"]
    assert SearchModel(tmp_path / "models").is_installed()
    assert not old.parent.exists()  # labels don't need their own model any more


def test_a_linked_old_label_model_is_only_unlinked(tmp_path, monkeypatch):
    monkeypatch.setattr(assets, "_open", lambda _url: _Response(b"data", 4))
    (tmp_path / "shared").mkdir()
    (tmp_path / "models").mkdir()
    (tmp_path / "models" / "clip").symlink_to(tmp_path / "shared")
    assets.download_search_model(data_folder(tmp_path))
    assert (tmp_path / "shared").is_dir() and not (tmp_path / "models" / "clip").is_symlink()


def test_a_download_that_ends_early_leaves_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(assets, "_open", lambda _url: _Response(b"half", 8))
    with pytest.raises(OSError, match="4 of 8 bytes"):
        assets._download_large("https://example.test/model.onnx", tmp_path / "model.onnx")
    assert list(tmp_path.iterdir()) == []
