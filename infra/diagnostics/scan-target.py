#!/usr/bin/env python3
"""Find strong gallery matches for one actor in a bounded video interval."""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import cv2
import numpy as np

from xray.config import load_settings
from xray.db import Database
from xray.media.stream import VideoReadError, close_video, frame_from_url
from xray.recognition import OpenCvSFaceBackend
from xray.recognition.matching import match_embedding


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("media_match")
    parser.add_argument("target_external_id")
    parser.add_argument("--start", type=float, default=0.0)
    parser.add_argument("--end", type=float)
    parser.add_argument("--step", type=float, default=30.0)
    parser.add_argument("--limit", type=int, default=30)
    args = parser.parse_args()
    if not math.isfinite(args.step) or args.step <= 0:
        parser.error("--step must be finite and positive")
    if not math.isfinite(args.start) or (args.end is not None and not math.isfinite(args.end)):
        parser.error("--start and --end must be finite")

    settings = load_settings()
    database = Database(settings.database.path)
    recognizer = OpenCvSFaceBackend(settings)
    with database.connect() as connection:
        row = connection.execute(
            "SELECT id, path, duration FROM media WHERE path LIKE ? ORDER BY updated_at DESC LIMIT 1",
            ("%" + args.media_match + "%",),
        ).fetchone()
    if row is None:
        raise SystemExit("matching media was not found")
    path = Path(row["path"])
    if not path.is_file():
        raise SystemExit("matching media is not a local video file")
    gallery = database.gallery_for_media(
        int(row["id"]), recognizer.model_id, recognizer.model_version
    )
    targets = [entry for entry in gallery if entry["external_id"] == args.target_external_id]
    if not targets:
        raise SystemExit("target has no gallery embedding")

    source = str(path.resolve())
    duration = float(row["duration"])
    end = duration if args.end is None else min(duration, args.end)
    if not math.isfinite(end) or end + args.step == end:
        parser.error("the scan interval cannot be sampled with this step")
    results = []
    position = max(0.0, args.start)
    try:
        while position <= end and position < duration:
            try:
                image = frame_from_url(source, position)
            except VideoReadError:
                image = None
            if image is not None:
                height, width = image.shape[:2]
                if width > settings.media.max_decode_width:
                    scale = settings.media.max_decode_width / width
                    image = cv2.resize(image, (round(width * scale), round(height * scale)))
                for face in recognizer.detect(image):
                    vector = recognizer.embed(recognizer.align(image, face))
                    match = match_embedding(
                        vector, gallery,
                        settings.recognition.match_threshold,
                        settings.recognition.match_margin,
                    )
                    target_score = max(
                        float(np.dot(vector, entry["vector"])) for entry in targets
                    )
                    results.append(
                        {
                            "timestamp": round(position, 3),
                            "target_similarity": round(target_score, 4),
                            "best": match.candidate,
                            "best_similarity": round(match.best, 4),
                            "margin": round(match.margin, 4),
                            "bbox": [round(value, 1) for value in face.bbox],
                            "confidence": round(face.detector_confidence, 4),
                        }
                    )
            position += args.step
    finally:
        close_video(source)
    results.sort(key=lambda item: item["target_similarity"], reverse=True)
    print(json.dumps(results[: args.limit], indent=2))


if __name__ == "__main__":
    main()
