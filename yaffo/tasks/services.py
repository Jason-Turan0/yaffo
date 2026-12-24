"""What a worker gives its tasks, as `task.services`.

The worker's entry point builds it. It is defined here so that tasks can name the type
without importing an entry point. A task takes what it needs and passes that on; it never
passes the whole object further down."""
from __future__ import annotations

from dataclasses import dataclass

from yaffo.lib.data_dir import DataDir
from yaffo.lib.faces.face_analysis import FaceDetector
from yaffo.lib.labeling.image_classifier import LabelModel
from yaffo.lib.media.exiftool import ExifTool
from yaffo.lib.media.ffmpeg import Ffmpeg
from yaffo.lib.secrets import SecretStore
from yaffo.lib.site_agents.api_keys import ApiKeys
from yaffo.lib.site_agents.model_clients import ModelClients
from yaffo.lib.sync.peer_client import Transport
from yaffo.lib.trash import Trash


@dataclass(frozen=True)
class WorkerServices:
    data_dir: DataDir
    faces: FaceDetector
    labels: LabelModel
    exiftool: ExifTool
    ffmpeg: Ffmpeg
    model_clients: ModelClients
    api_keys: ApiKeys
    secrets: SecretStore
    # How a sync reaches the P2P engine, which runs in the web process.
    peer_transport: Transport
    trash: Trash
