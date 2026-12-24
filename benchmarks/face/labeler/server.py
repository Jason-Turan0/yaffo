"""Review UI for the face test set (see ../build_testset/select_sample.py).

Serves a single-page labeler over the test set folder and writes verified labels to
``labels.json`` next to ``manifest.json``. Nothing here touches the Yaffo DB.

"Lighter" review rules:
  - trusted (not shown): ASSIGNED faces with similarity >= TRUST_SIMILARITY; a seeded
    random SPOT_CHECK of them are put back in the queue to estimate their error rate
  - reviewed: every other face, every bucket-A (representative) item -- so detection
    recall is measured on an unbiased sample -- and every item with no faces
  - items made only of trusted faces (outside bucket A, not spot-checked) are written
    straight to labels.json with source "trusted"

Usage:
    ../venv/bin/python server.py [--testset DIR] [--port 5055]
"""
from __future__ import annotations

import argparse
import json
import random
import subprocess
import threading
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from urllib.parse import urlparse

import pillow_heif
from PIL import Image, ImageFile, ImageOps

pillow_heif.register_heif_opener()
ImageFile.LOAD_TRUNCATED_IMAGES = True

HERE = Path(__file__).resolve().parent
DEFAULT_TESTSET = Path("/Volumes/Jason-SDHC/yaffo-testset")
DEFAULT_FFMPEG = Path.home() / "Library/Application Support/yaffo/ffmpeg/ffmpeg"

PROPOSAL_IOU = 0.4  # a saved face this close to a proposal resolves it
TRUST_SIMILARITY = 0.55
SPOT_CHECK = 50
SPOT_SEED = 20261111
RENDER_MAX_SIDE = 1600

# Mirrors yaffo/lib/indexing/index_video.py frame sampling.
FACE_SAMPLE_INTERVAL = 3.0
FACE_SAMPLE_MAX_FRAMES = 20
POSTER_FALLBACK_OFFSET = 1.0


def sample_offsets(duration: float | None) -> list[float]:
    if not duration or duration <= 0:
        return [POSTER_FALLBACK_OFFSET]
    n = min(FACE_SAMPLE_MAX_FRAMES, max(1, int(duration // FACE_SAMPLE_INTERVAL)))
    return [duration * (i + 1) / (n + 1) for i in range(n)]


def box_iou(a: dict, b: dict) -> float:
    ix = max(0, min(a["right"], b["right"]) - max(a["left"], b["left"]))
    iy = max(0, min(a["bottom"], b["bottom"]) - max(a["top"], b["top"]))
    inter = ix * iy
    area = lambda x: (x["right"] - x["left"]) * (x["bottom"] - x["top"])
    union = area(a) + area(b) - inter
    return inter / union if union else 0.0


def is_trusted(face: dict) -> bool:
    return face["status"] == "ASSIGNED" and (face.get("similarity") or 0) >= TRUST_SIMILARITY


class Store:
    def __init__(self, testset: Path, ffmpeg: Path):
        self.root = testset
        self.ffmpeg = ffmpeg
        self.cache = testset / "_cache"
        self.cache.mkdir(exist_ok=True)
        self.manifest = json.loads((testset / "manifest.json").read_text())
        self.labels_path = testset / "labels.json"
        self.lock = threading.Lock()
        self.items: dict[str, dict] = {}
        for kind in ("photos", "videos"):
            for item in self.manifest[kind]:
                item["kind"] = kind[:-1]
                self.items[item["id"]] = item
        self.people = sorted(
            self.manifest["people"],
            key=lambda n: -sum(1 for i in self.items.values() for f in i["prefill_faces"] if f["person"] == n),
        )
        trusted = [(i["id"], f["face_id"]) for i in self.items.values()
                   for f in i["prefill_faces"] if is_trusted(f)]
        self.spot = set(random.Random(SPOT_SEED).sample(trusted, min(SPOT_CHECK, len(trusted))))
        self.labels = self._load_labels()
        # Detections that matched no labeled face (../propose_faces.py): shown as
        # proposed faces until the reviewer decides each one.
        proposals_path = testset / "proposals.json"
        self.proposals: dict[str, list[dict]] = (
            json.loads(proposals_path.read_text())["items"] if proposals_path.exists() else {})
        self.queue = [i["id"] for i in self.items.values() if self._needs_review(i)]
        self._write_trusted_items()

    # -- labels -------------------------------------------------------------- #
    def _load_labels(self) -> dict:
        if self.labels_path.exists():
            return json.loads(self.labels_path.read_text())
        return {
            "version": 1,
            "rules": {"trust_similarity": TRUST_SIMILARITY, "spot_check": SPOT_CHECK, "spot_seed": SPOT_SEED},
            "items": {},
        }

    def _save(self) -> None:
        tmp = self.labels_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self.labels, indent=1))
        tmp.replace(self.labels_path)

    def _needs_review(self, item: dict) -> bool:
        faces = item["prefill_faces"]
        return (
            item["bucket"] == "A"
            or not faces
            or item["kind"] == "video"
            or any(not is_trusted(f) or (item["id"], f["face_id"]) in self.spot for f in faces)
        )

    def _trusted_face(self, item_id: str, f: dict) -> dict:
        return {"face_id": f["face_id"], "box": f["box"], "frame_index": f.get("frame_index"),
                "identity": f["person"], "flags": [], "source": "trusted"}

    def _write_trusted_items(self) -> None:
        changed = False
        for item in self.items.values():
            if item["id"] in self.queue or item["id"] in self.labels["items"]:
                continue
            self.labels["items"][item["id"]] = {
                "source": "trusted",
                "missed_faces_checked": False,
                "faces": [self._trusted_face(item["id"], f) for f in item["prefill_faces"]],
            }
            changed = True
        if changed:
            with self.lock:
                self._save()

    def save_item(self, item_id: str, payload: dict) -> None:
        item = self.items[item_id]
        record = {
            "source": "reviewed",
            "reviewed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "missed_faces_checked": item["kind"] == "photo",
            "faces": payload["faces"],
        }
        if payload.get("excluded"):
            # unusable as ground truth (corrupt file, boxes that can't be trusted, ...);
            # loaders drop the whole item
            record["excluded"] = True
            record["exclude_reason"] = payload.get("exclude_reason") or "corrupt"
        if item["kind"] == "video":
            record["present"] = payload.get("present", [])
            record["strangers_present"] = bool(payload.get("strangers_present"))
        with self.lock:
            self.labels["items"][item_id] = record
            self._save()

    # -- views --------------------------------------------------------------- #
    def item_view(self, item_id: str) -> dict:
        item = self.items[item_id]
        faces = []
        for f in item["prefill_faces"]:
            spot = (item_id, f["face_id"]) in self.spot
            faces.append({**f, "trusted": is_trusted(f) and not spot, "spot_check": spot})
        for prop in self.pending_proposals(item_id):
            box = {k: prop[k] for k in ("top", "right", "bottom", "left")}
            faces.append({"face_id": None, "box": box, "status": "PROPOSED", "person": None,
                          "proposed_by": prop.get("backend", "insightface-scrfd-arcface"),
                          "similarity": None, "det_score": None, "life_stage": None,
                          "frame_index": None, "proposed": True, "trusted": False, "spot_check": False})
        view = {k: item[k] for k in ("id", "kind", "bucket", "stratum", "tags", "labels",
                                     "date_taken", "split", "source_path")}
        view["faces"] = faces
        view["label"] = self.labels["items"].get(item_id)
        # trusted-only items aren't queued but can still be opened by URL
        view["position"] = self.queue.index(item_id) if item_id in self.queue else -1
        if item["kind"] == "photo":
            view["upright_size"] = self.photo_size(item)
        else:
            view["frame_count"] = len(sample_offsets(item.get("duration_seconds")))
            view["duration_seconds"] = item.get("duration_seconds")
        return view

    def pending_proposals(self, item_id: str) -> list[dict]:
        saved = self.labels["items"].get(item_id, {}).get("faces", [])
        return [b for b in self.proposals.get(item_id, [])
                if not any(box_iou(b, f["box"]) >= PROPOSAL_IOU for f in saved)]

    def summary(self) -> dict:
        done = [i for i in self.queue if self.labels["items"].get(i, {}).get("source") == "reviewed"
                and not self.pending_proposals(i)]
        return {
            "people": self.people,
            "queue": self.queue,
            "reviewed": done,
            "trusted_items": sum(1 for v in self.labels["items"].values() if v["source"] == "trusted"),
            "spot_checks": len(self.spot),
        }

    # -- media --------------------------------------------------------------- #
    def _upright(self, item: dict) -> Image.Image:
        img = ImageOps.exif_transpose(Image.open(self.root / item["file"]))
        return img.convert("RGB") if img.mode != "RGB" else img

    def photo_size(self, item: dict) -> list[int]:
        meta = self.cache / f"{item['id']}.size.json"
        if not meta.exists():
            self.photo_jpeg(item)
        return json.loads(meta.read_text())

    def photo_jpeg(self, item: dict) -> Path:
        out = self.cache / f"{item['id']}.jpg"
        if not out.exists():
            img = self._upright(item)
            (self.cache / f"{item['id']}.size.json").write_text(json.dumps(list(img.size)))
            img.thumbnail((RENDER_MAX_SIDE, RENDER_MAX_SIDE))
            buf = BytesIO()
            img.save(buf, "JPEG", quality=88)
            out.write_bytes(buf.getvalue())
        return out

    def video_frame(self, item: dict, index: int) -> Path | None:
        offsets = sample_offsets(item.get("duration_seconds"))
        if not 0 <= index < len(offsets):
            return None
        out = self.cache / f"{item['id']}_f{index}.jpg"
        if not out.exists():
            subprocess.run(
                [str(self.ffmpeg), "-hide_banner", "-loglevel", "error", "-ss", f"{offsets[index]:.3f}",
                 "-i", str(self.root / item["file"]), "-frames:v", "1", "-q:v", "3", "-y", str(out)],
                capture_output=True, timeout=60,
            )
        return out if out.exists() else None


class Handler(SimpleHTTPRequestHandler):
    store: Store

    def log_message(self, fmt, *args):  # keep the terminal quiet
        pass

    def _json(self, data, status=HTTPStatus.OK):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _file(self, path: Path, ctype: str):
        data = path.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "max-age=3600")
        self.end_headers()
        self.wfile.write(data)

    def _video(self, path: Path):
        """Range-aware so Safari/Chrome can seek the clip."""
        size = path.stat().st_size
        ctype = "video/quicktime" if path.suffix == ".mov" else "video/mp4"
        rng = self.headers.get("Range")
        start, end = 0, size - 1
        if rng and rng.startswith("bytes="):
            a, _, b = rng[6:].partition("-")
            start = int(a) if a else max(0, size - int(b))
            end = int(b) if a and b else size - 1
            self.send_response(HTTPStatus.PARTIAL_CONTENT)
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        else:
            self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        self.end_headers()
        with path.open("rb") as f:
            f.seek(start)
            left = end - start + 1
            while left > 0:
                chunk = f.read(min(1 << 20, left))
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    return
                left -= len(chunk)

    def do_GET(self):
        parts = urlparse(self.path).path.strip("/").split("/")
        s = self.store
        if parts == [""]:
            return self._file(HERE / "index.html", "text/html; charset=utf-8")
        if parts == ["api", "summary"]:
            return self._json(s.summary())
        if len(parts) == 3 and parts[:2] == ["api", "item"] and parts[2] in s.items:
            return self._json(s.item_view(parts[2]))
        if len(parts) == 2 and parts[0] == "img" and parts[1] in s.items:
            return self._file(s.photo_jpeg(s.items[parts[1]]), "image/jpeg")
        if len(parts) == 3 and parts[0] == "frame" and parts[1] in s.items and parts[2].isdigit():
            out = s.video_frame(s.items[parts[1]], int(parts[2]))
            return self._file(out, "image/jpeg") if out else self.send_error(404)
        if len(parts) == 2 and parts[0] == "video" and parts[1] in s.items:
            return self._video(s.root / s.items[parts[1]]["file"])
        self.send_error(404)

    def do_POST(self):
        parts = urlparse(self.path).path.strip("/").split("/")
        if len(parts) == 3 and parts[:2] == ["api", "label"] and parts[2] in self.store.items:
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            self.store.save_item(parts[2], payload)
            return self._json({"ok": True})
        self.send_error(404)


def main() -> None:
    ap = argparse.ArgumentParser(description="Face test set labeler")
    ap.add_argument("--testset", type=Path, default=DEFAULT_TESTSET)
    ap.add_argument("--ffmpeg", type=Path, default=DEFAULT_FFMPEG)
    ap.add_argument("--port", type=int, default=5055)
    args = ap.parse_args()
    Handler.store = Store(args.testset, args.ffmpeg)
    st = Handler.store.summary()
    print(f"queue {len(st['queue'])} items ({len(st['reviewed'])} reviewed), "
          f"{st['trusted_items']} trusted items skipped, {st['spot_checks']} spot checks")
    print(f"labeler on http://127.0.0.1:{args.port}/")
    ThreadingHTTPServer(("127.0.0.1", args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
