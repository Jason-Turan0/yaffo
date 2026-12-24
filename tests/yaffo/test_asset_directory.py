from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

import yaffo
from yaffo.lib.common import STATIC_DIR

pytestmark = pytest.mark.unit


def test_asset_directory_can_be_separate_from_mutable_data(tmp_path):
    data_dir = tmp_path / "data"
    asset_dir = tmp_path / "read-only-assets"
    environment = {
        **os.environ,
        "YAFFO_DATA_DIR": str(data_dir),
        "YAFFO_ASSET_DIR": str(asset_dir),
    }
    output = subprocess.check_output(
        [
            sys.executable,
            "-c",
            (
                "from yaffo.lib.common import DB_PATH, FFMPEG_DIR, MODEL_CACHE_DIR; "
                "print(DB_PATH); print(MODEL_CACHE_DIR); print(FFMPEG_DIR)"
            ),
        ],
        env=environment,
        text=True,
    ).splitlines()

    assert output == [
        str(data_dir / "yaffo.db"),
        str(asset_dir / "models"),
        str(asset_dir / "ffmpeg"),
    ]


def test_static_directory_is_the_one_in_the_package():
    assert STATIC_DIR == Path(yaffo.__file__).resolve().parent / "web" / "static"
    assert (STATIC_DIR / "tokens.css").is_file()


def test_static_directory_in_the_packaged_app_is_where_the_spec_puts_it(tmp_path):
    output = subprocess.check_output(
        [
            sys.executable,
            "-c",
            (
                "import sys; sys.frozen = True; sys._MEIPASS = sys.argv[1]; "
                "from yaffo.lib.common import STATIC_DIR; print(STATIC_DIR)"
            ),
            str(tmp_path / "bundle"),
        ],
        env={**os.environ, "YAFFO_DATA_DIR": str(tmp_path / "data")},
        text=True,
    ).strip()

    assert output == str(tmp_path / "bundle" / "yaffo" / "web" / "static")
