"""What the web process gives its routes. `create_app` keeps one `WebServices` on the app;
a route reads it with `web_services()` and passes plain arguments to shared code."""
from __future__ import annotations

import os
from dataclasses import dataclass

from flask import Flask, current_app

from yaffo.lib.data_dir import DataDir
from yaffo.lib.faces.face_analysis import FaceDetector
from yaffo.lib.media.exiftool import ExifTool
from yaffo.lib.media.ffmpeg import Ffmpeg
from yaffo.lib.run_mode import RunMode
from yaffo.lib.search.media_search import MediaSearch
from yaffo.lib.search.search_model import SearchModel
from yaffo.lib.secrets import NoSecrets, SecretStore, secret_store
from yaffo.lib.site_agents.api_keys import ApiKeys
from yaffo.lib.sync.peer_client import Transport, in_process_transport
from yaffo.lib.trash import Trash, move_to_trash

_EXTENSION = "yaffo_services"


@dataclass(frozen=True)
class WebServices:
    """The web process only asks if the models and tools are installed, and where. It never
    runs the tools, and loads one model: the phrase encoder, while people are searching."""
    data_dir: DataDir
    faces: FaceDetector
    search: MediaSearch
    exiftool: ExifTool
    ffmpeg: Ffmpeg
    secrets: SecretStore
    api_keys: ApiKeys
    run_mode: RunMode
    trash: Trash


def build_web_services(data_dir: DataDir, run_mode: RunMode) -> WebServices:
    """The public demo gets no secrets, not even an API key from the environment."""
    secrets = NoSecrets() if run_mode.demo else secret_store(os.environ)
    return WebServices(
        data_dir=data_dir,
        faces=FaceDetector(data_dir.models),
        search=MediaSearch(SearchModel(data_dir.models)),
        exiftool=ExifTool(data_dir.assets),
        ffmpeg=Ffmpeg(data_dir.ffmpeg),
        secrets=secrets,
        api_keys=ApiKeys(secrets, {} if run_mode.demo else os.environ),
        run_mode=run_mode,
        trash=move_to_trash,
    )


def init_web_services(app: Flask, services: WebServices) -> None:
    app.extensions[_EXTENSION] = services


def web_services() -> WebServices:
    return current_app.extensions[_EXTENSION]


def peer_transport() -> Transport:
    """The way to the P2P engine from a route. The engine, if it's on, runs in this process,
    so this calls the internal API without a socket."""
    return in_process_transport(current_app._get_current_object())
