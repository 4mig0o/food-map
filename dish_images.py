"""Rank within-dish presentation frames; a face-free frame is not verified food."""

from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path

from analysis_jobs import AnalysisJobManager


class LocalFrameScorer:
    def __init__(self, root):
        self.root = Path(root)
        self.detector = None
        self.error = "本地人物筛选模型不可用，选图仍需人工核对"
        self.lock = threading.Lock()
        self.model_key = "unavailable"
        try:
            import cv2
            model = self.root / "models/yunet/face_detection_yunet_2023mar.onnx"
            if model.is_file() and hasattr(cv2, "FaceDetectorYN_create"):
                self.model_key = hashlib.sha256(model.read_bytes()).hexdigest()
                self.detector = cv2.FaceDetectorYN_create(str(model), "", (320, 320), 0.7, 0.3, 5000)
                self.error = ""
        except Exception:
            self.model_key = "unavailable"

    def score(self, path):
        try:
            import cv2
            import numpy as np
            image = cv2.imread(str(path))
            if image is None:
                raise ValueError("cannot decode")
            height, width = image.shape[:2]
            scaled = cv2.resize(image, (max(32, round(width * 384 / height)), 384))
            face_ratio = None
            if self.detector is not None:
                with self.lock:
                    self.detector.setInputSize((scaled.shape[1], scaled.shape[0]))
                    _, faces = self.detector.detect(scaled)
                face_ratio = max((float(face[2] * face[3]) / (scaled.shape[0] * scaled.shape[1]) for face in faces), default=0) if faces is not None else 0
            gray = cv2.cvtColor(scaled, cv2.COLOR_BGR2GRAY)
            center = gray[round(gray.shape[0] * 0.15):round(gray.shape[0] * 0.85)]
            contrast = float(center.std())
            sharpness = float(cv2.Laplacian(center, cv2.CV_64F).var())
            low = cv2.resize(gray, (32, 32)).astype("float32")
            low_dct = cv2.dct(low)[:8, :8].reshape(-1)[1:]
            median = float(np.median(low_dct))
            phash = f"{sum((1 << index) for index, value in enumerate(low_dct) if value > median):016x}"
            black = float(gray.mean()) < 5 and contrast < 5
            kind = "black-frame" if black else "person-shot" if face_ratio is not None and face_ratio >= 0.02 else "detail-candidate" if contrast >= 12 else "unclassified"
            return {"status": "checked", "kind": kind, "faceRatio": round(face_ratio, 4) if face_ratio is not None else None, "sharpness": round(sharpness, 2), "phash": phash, "blackFrame": black}
        except Exception:
            return {"status": "failed", "kind": "unclassified", "faceRatio": None}

    def score_frames(self, workdir, images, progress=None, check_cancelled=None):
        path = Path(workdir) / "frame-visual-scores.json"
        try:
            cache = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            cache = {}
        cached = cache.get("frames", {}) if cache.get("modelKey") == self.model_key else {}
        scored = {}
        for index, image in enumerate(images):
            if check_cancelled:
                check_cancelled()
            if progress and index % 40 == 0:
                progress("image-selection", f"正在区分人物镜头与展示画面：{index}/{len(images)}")
            source = (self.root / image).resolve()
            if not source.is_relative_to(self.root.resolve()) or not source.is_file():
                continue
            signature = f"{source.stat().st_size}:{source.stat().st_mtime_ns}"
            previous = cached.get(image, {})
            profile = previous if previous.get("signature") == signature and previous.get("status") == "checked" else {**self.score(source), "signature": signature}
            scored[image] = profile
        AnalysisJobManager._write(path, {"modelKey": self.model_key, "frames": scored})
        return scored


def select_presentation_images(candidates, frame_times, profiles):
    # Shared by cache refresh and normal analysis.
    for candidate in candidates:
        observations = candidate.get("observations", [])
        anchor = float(candidate.get("sourceTime") or 0)
        name = str(candidate.get("baseName") or candidate.get("name") or "")
        # A dish episode is bounded by rows that carry structure (a price or an
        # introduction), not by the provisional lexical tier: under the
        # structural rule a short unpriced caption is no longer a boundary,
        # while a priced table row is.
        def boundary(other):
            if other is candidate:
                return False
            if other.get("hasStructure") is not None:
                return bool(other["hasStructure"])
            return other.get("reviewTier") != "clue"
        prior_dish_times = [float(other.get("sourceTime") or 0) for other in candidates
                            if boundary(other) and str(other.get("baseName") or other.get("name") or "") != name
                            and float(other.get("sourceTime") or 0) < anchor - 0.25]
        later_dish_times = [float(other.get("sourceTime") or 0) for other in candidates
                            if boundary(other) and str(other.get("baseName") or other.get("name") or "") != name
                            and float(other.get("sourceTime") or 0) > anchor + 0.25]
        episode_start = max(anchor - 30.0, max(prior_dish_times, default=float("-inf")) + 1.5)
        next_dish_boundary = min(later_dish_times, default=float("inf")) - 1.5
        episode_end = min(anchor + 30.0, next_dish_boundary)

        def in_episode(stamp):
            return episode_start <= stamp <= episode_end

        episode_observations = [item for item in observations if item.get("time") is not None and in_episode(float(item["time"]))]
        order = [item for item in episode_observations if item.get("phase") == "order"]
        shown = [item for item in episode_observations if item.get("phase") != "order"]
        candidate["orderTimes"] = sorted({item["time"] for item in observations if item.get("phase") == "order"})
        evidence_times = sorted({float(item.get("time")) for item in shown if item.get("time") is not None})
        if not evidence_times and shown:
            evidence_times = [anchor]
        windows = [
            (max(0.0, stamp - 1.25), min(stamp + 1.25, next_dish_boundary))
            for stamp in evidence_times
            if stamp - 1.25 <= next_dish_boundary
        ]

        def in_presentation_window(stamp):
            return any(start <= stamp <= end for start, end in windows)

        entries = {}
        for item in candidate.get("imageCandidates", []):
            if not item.get("image") or item.get("time") is None:
                continue
            stamp = float(item["time"])
            phase = item.get("phase", "presentation")
            if not in_episode(stamp) or (phase != "order" and not in_presentation_window(stamp)):
                continue
            entries[item["image"]] = {**item, **profiles.get(item["image"], {}), "phase": phase}
        for image, stamp in frame_times.items():
            if in_presentation_window(float(stamp)):
                entries[image] = {"image": image, "time": stamp, "phase": "presentation", "relation": "caption-neighborhood", **profiles.get(image, {})}
        for image, entry in entries.items():
            entry["inCurrentPresentation"] = entry.get("phase") != "order" and in_presentation_window(float(entry.get("time") or 0))
        def key(entry):
            kind = entry.get("kind", "unclassified")
            return (not entry["inCurrentPresentation"], entry.get("relation") != "visible-text", bool(entry.get("blackFrame")),
                    entry.get("phase") == "order", kind == "person-shot",
                    -float(entry.get("sharpness") or 0), abs(float(entry.get("time") or 0) - anchor))
        ranked = []
        shot_counts = []
        for entry in sorted(entries.values(), key=key):
            if entry.get("blackFrame"):
                continue
            phash = entry.get("phash")
            stamp = float(entry.get("time") or 0)
            duplicate = next((seen for seen in shot_counts if phash and seen[0] and abs(stamp - seen[1]) <= 2.5 and (int(phash, 16) ^ int(seen[0], 16)).bit_count() <= 7), None)
            if duplicate:
                if duplicate[2] >= 2:
                    continue
                duplicate[2] += 1
            else:
                shot_counts.append([phash, stamp, 1])
            ranked.append(entry)
        ranked = ranked[:12]
        selection_window = {"episodeStart": episode_start, "episodeEnd": episode_end}
        if shown and ranked:
            candidate.update(image="", imageTime=None)
            candidate["imageSelection"] = {**selection_window, "status": "needs-human-selection", "reason": "只提供菜名/报价字幕邻近的去重画面；本地规则无法验证食物语义，不自动指定主图。", "evidenceTime": anchor, "manualReviewRequired": True}
        else:
            candidate.update(image="", imageTime=None, imageSelection={**selection_window, "status": "needs-presentation", "reason": "尚无足够清晰的对应展示画面，主图留空；候选截图仅供人工选择。", "evidenceTime": anchor, "manualReviewRequired": True})
        candidate["imageCandidates"] = ranked
        candidate["contextImages"] = [item["image"] for item in ranked if item["image"] != candidate.get("image")]
    from dish_quality import apply_quality
    video_id = next((part for image in profiles for part in image.replace(chr(92), '/').split('/') if part.startswith('BV')), '')
    return apply_quality(candidates, video_id, profiles)
