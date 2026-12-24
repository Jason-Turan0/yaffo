"""One-off: correct prefill (and already-saved label) boxes for photos indexed before
the upright-detection fix, in place in the test set.

Affected photos: stored width is null (old indexer) and the file's EXIF orientation
is not 1. Their boxes are in raw-buffer pixels; this maps them to upright pixels and
marks each fixed face with ``box_fixed_from_orientation``. Manually drawn label boxes
(face_id null) were drawn on the upright image and are left alone. Idempotent.

Stop the labeler first: it holds labels.json in memory and would overwrite the fix.

Usage:
    ../venv/bin/python fix_orientation.py [--testset DIR] [--dry-run]
"""
from __future__ import annotations

import argparse
import json
import socket
from pathlib import Path

from orientation import exif_orientation, raw_box_to_upright

DEFAULT_TESTSET = Path("/Volumes/Jason-SDHC/yaffo-testset")
LABELER_PORT = 5055


def labeler_running() -> bool:
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", LABELER_PORT)) == 0


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--testset", type=Path, default=DEFAULT_TESTSET)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    if not args.dry_run and labeler_running():
        raise SystemExit(f"labeler is listening on :{LABELER_PORT}; stop it first")

    manifest_path, labels_path = args.testset / "manifest.json", args.testset / "labels.json"
    manifest = json.loads(manifest_path.read_text())
    labels = json.loads(labels_path.read_text()) if labels_path.exists() else {"items": {}}

    fixed_items, fixed_faces, fixed_labels = 0, 0, 0
    for photo in manifest["photos"]:
        if photo["width"] is not None or not photo["prefill_faces"]:
            continue
        orientation, raw_w, raw_h = exif_orientation(args.testset / photo["file"])
        if orientation == 1:
            continue
        mapping = {}
        for face in photo["prefill_faces"]:
            if face.get("box_fixed_from_orientation"):
                mapping[face["face_id"]] = face["box"]
                continue
            face["raw_box"] = face["box"]
            face["box"] = raw_box_to_upright(face["box"], orientation, raw_w, raw_h)
            face["box_fixed_from_orientation"] = orientation
            mapping[face["face_id"]] = face["box"]
            fixed_faces += 1
        photo["orientation_fixed"] = orientation
        fixed_items += 1
        for face in labels["items"].get(photo["id"], {}).get("faces", []):
            if face.get("face_id") in mapping and face["box"] != mapping[face["face_id"]]:
                face["box"] = mapping[face["face_id"]]
                face["box_fixed_from_orientation"] = orientation
                fixed_labels += 1

    print(f"fixed {fixed_faces} prefill faces in {fixed_items} photos; {fixed_labels} saved label boxes")
    if args.dry_run:
        return
    manifest_path.write_text(json.dumps(manifest, indent=2))
    if labels_path.exists():
        labels_path.write_text(json.dumps(labels, indent=1))
    print("wrote manifest.json and labels.json")


if __name__ == "__main__":
    main()
