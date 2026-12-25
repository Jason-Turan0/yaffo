"""Stand-ins for the services that tasks and indexing are given."""
import shutil
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np

from yaffo.lib.data_dir import DataDir
from yaffo.lib.run_mode import RunMode
from yaffo.lib.secrets import InMemorySecrets
from yaffo.lib.site_agents.api_keys import ApiKeys
from yaffo.lib.site_agents.model_clients import providers
from yaffo.lib.faces.face_analysis import DetectedFace, DetectionSettings
from yaffo.lib.site_agents.model_clients import (
    AgentLimits, ModelClient, ModelResponse, ToolCall, ToolCallResult, Usage,
)
from yaffo.lib.trash import no_trash
from yaffo.web.services import WebServices, build_web_services


class FakeFaceDetector:
    """Finds the same `faces` in every image, or raises `error`. Keeps the shape of each
    image it was given."""

    def __init__(self, faces: Sequence[DetectedFace] = (), error: Exception | None = None) -> None:
        self.faces = list(faces)
        self.error = error
        self.shapes: list[tuple[int, ...]] = []

    def detect(self, image_rgb: np.ndarray, settings: DetectionSettings) -> list[DetectedFace]:
        self.shapes.append(image_rgb.shape)
        if self.error is not None:
            raise self.error
        return self.faces


class FakeSearchModel:
    """`phrases` maps a phrase to its vector; `image` turns a photo into one."""

    def __init__(self, phrases: dict[str, np.ndarray] | None = None, image: Callable | None = None,
                 error: Exception | None = None, installed: bool = True) -> None:
        self.phrases = phrases or {}
        self.image = image
        self.error = error
        self.installed = installed
        self.asked: list[str] = []
        self.unloads = 0

    def is_installed(self) -> bool:
        return self.installed

    def embed_phrase(self, phrase: str) -> np.ndarray:
        self.asked.append(phrase)
        if self.error is not None:
            raise self.error
        return self.phrases[phrase]

    def embed_image(self, image) -> np.ndarray:
        if self.error is not None:
            raise self.error
        return self.image(image)

    def unload(self) -> None:
        self.unloads += 1


class FakeExifTool:
    """`data` is what every file's metadata reads as, `tags` what `read_tags` returns.
    Keeps the arguments of each write."""

    def __init__(self, data: dict[str, Any] | None = None, tags: dict[str, Any] | None = None,
                 installed: bool = True) -> None:
        self.data = data
        self.tags = tags or {}
        self.installed = installed
        self.writes: list[list[str]] = []

    def is_installed(self) -> bool:
        return self.installed

    def read(self, path: Path) -> dict[str, Any] | None:
        return self.data if self.installed else None

    def read_batch(self, paths: list[Path]) -> dict[Path, dict[str, Any] | None]:
        return {path: self.read(path) for path in paths}

    def read_tags(self, path: Path, tags: list[str], timeout: float | None = None) -> dict[str, Any]:
        if not self.installed:
            raise FileNotFoundError("exiftool not available")
        return self.tags

    def write(self, args: list[str]) -> None:
        self.writes.append(args)


class FakeFfmpeg:
    """Writes `frame` as every frame, or fails when it is None. Keeps the video and offset
    of each grab."""

    def __init__(self, frame: bytes | None = b"frame", installed: bool = True) -> None:
        self.frame = frame
        self.installed = installed
        self.grabs: list[tuple[Path, float]] = []

    def is_installed(self) -> bool:
        return self.installed

    def grab_frame(self, video_path: Path, offset_seconds: float, out_path: Path) -> bool:
        self.grabs.append((video_path, offset_seconds))
        if not self.installed or self.frame is None:
            return False
        out_path.write_bytes(self.frame)
        return True


def says(text: str, stop_reason: str = "end_turn") -> ModelResponse:
    return ModelResponse(text, stop_reason, [], Usage(), None)


def uses_tool(name: str, args: dict[str, Any] | None = None, text: str = "") -> ModelResponse:
    return ModelResponse(text, "tool_use", [ToolCall(f"call-{name}", name, args or {})], Usage(), None)


# One model turn: the response, None when the API call fails, an exception to raise, or a
# function to call for the response, which can act as the user meanwhile.
ModelTurn = ModelResponse | Exception | Callable[[], ModelResponse | None] | None


class ScriptedModel(ModelClient):
    """Plays `turns` in order. Keeps the history and the messages it was given."""

    def __init__(self, turns: Sequence[ModelTurn], request: dict[str, Any]) -> None:
        self.model = request["model"]
        self.request = request
        self.history: list[tuple[str, str]] = []
        self.user_messages: list[str] = []
        self.tool_results: list[ToolCallResult] = []
        self._turns = list(turns)

    def add_user_message(self, content: Any) -> None:
        self.user_messages.append(content)

    def add_tool_result_message(self, results: list[ToolCallResult]) -> None:
        self.tool_results.extend(results)

    def load_history(self, turns: list[tuple[str, str]]) -> None:
        self.history.extend(turns)

    def call_model_api(self) -> ModelResponse | None:
        if not self._turns:
            raise AssertionError("the model was called more often than scripted")
        turn = self._turns.pop(0)
        if isinstance(turn, Exception):
            raise turn
        return turn() if callable(turn) else turn

    def set_system_prompt(self, prompt: str) -> None:
        self.request["system_prompt"] = prompt

    def set_output_schema(self, schema: dict) -> None:
        self.request["output_schema"] = schema


class ScriptedModelClients:
    """A `ModelClients` whose every conversation plays `turns`. `created` holds the clients."""

    def __init__(self, *turns: ModelTurn, limits: AgentLimits = AgentLimits()) -> None:
        self.turns = turns
        self.limits = limits
        self.created: list[ScriptedModel] = []

    def create(self, **request: Any) -> ScriptedModel:
        self.created.append(ScriptedModel(self.turns, request))
        return self.created[-1]

    @property
    def model(self) -> ScriptedModel:
        """The latest client made."""
        return self.created[-1]


def api_keys_with(key: str | None) -> ApiKeys:
    """API keys from memory only: `key` for every provider, or none at all."""
    names = [provider.keychain_key for provider in providers.PROVIDERS] if key else []
    return ApiKeys(InMemorySecrets({name: key for name in names}), {})


NORMAL_MODE = RunMode(demo=False)


def no_peer_transport(method, path, params, body, timeout):
    """The connection to the P2P engine, for a test that shouldn't use it."""
    raise AssertionError(f"this test has no P2P engine, but {method} {path} was called")


class FakeTrash:
    """Moves files into `folder` instead of the system Trash."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        folder.mkdir(exist_ok=True)

    def __call__(self, path: Path) -> None:
        shutil.move(path, self.folder / f"{len(list(self.folder.iterdir()))}-{path.name}")


def data_folder(root: Path) -> DataDir:
    """A data folder in the test's own folder, tools and models included."""
    return DataDir(root=root, assets=root)


def web_test_services(root: Path) -> WebServices:
    """The web app's services in the test's own folder, with no secrets, keys or Trash."""
    secrets = InMemorySecrets()
    return replace(build_web_services(data_folder(root), NORMAL_MODE),
                   secrets=secrets, api_keys=ApiKeys(secrets, {}), trash=no_trash)
