"""What the worker's entry point builds, and what importing it costs the host."""
import subprocess
import sys

import pytest

from yaffo.entrypoints import task_worker

pytestmark = pytest.mark.unit


def test_build_gives_tasks_what_each_folder_holds(tmp_path):
    folder = tmp_path / "models" / "insightface" / "models" / "buffalo_l"
    folder.mkdir(parents=True)
    for name in ("det_10g.onnx", "w600k_r50.onnx", "genderage.onnx"):
        (folder / name).touch()

    assets, ffmpeg_dir = tmp_path / "assets", tmp_path / "ffmpeg"
    ffmpeg_dir.mkdir()
    for name in ("ffmpeg", "ffmpeg.exe"):
        (ffmpeg_dir / name).touch()

    services = task_worker.build(tmp_path / "test.db", tmp_path / "models", assets, ffmpeg_dir,
                                 tmp_path / "model_logs", tmp_path).services

    assert services.faces.path == folder
    assert not services.labels.is_installed()
    assert not services.exiftool.is_installed()
    assert services.ffmpeg.is_installed()


def test_importing_the_entry_point_does_not_load_the_model_code():
    # The host imports it, to start workers.
    code = ("import sys, yaffo.entrypoints.task_host; "
            "print([m for m in ('yaffo.lib.faces.face_analysis', 'yaffo.tasks.services', "
            "'yaffo.lib.media.exiftool', 'yaffo.lib.media.ffmpeg', 'cv2', 'anthropic', 'openai', "
            "'onnxruntime') if m in sys.modules])")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True, timeout=60)
    assert out.stdout.strip().splitlines()[-1] == "[]"
