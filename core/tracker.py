"""YOLOv8 + ByteTrack multi-object vehicle tracker for CCTV density analysis."""

from __future__ import annotations

import gc
import math
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Sequence

import numpy as np
from PIL import Image

from core.roi import COCO_VEHICLE_CLASSES, Detection

DEFAULT_BYTETRACK_CONFIG: dict[str, object] = {
    "tracker_type": "bytetrack",
    "track_high_thresh": 0.25,
    "track_low_thresh": 0.10,
    "new_track_thresh": 0.25,
    "track_buffer": 30,
    "match_thresh": 0.80,
    "fuse_score": True,
}


def resolve_weights_path(explicit: Path | str | None = None) -> Path | str:
    """Locate local yolov8m.pt weights (local folder, env, sibling cache) or fall back to hub name."""
    candidates: list[Path] = []
    if explicit:
        path = Path(explicit).expanduser()
        if path.is_file():
            return path.resolve()
        raise FileNotFoundError(f"YOLO weights file not found: {path}")

    env_path = os.getenv("TRAFFIC_YOLO_WEIGHTS", "").strip()
    if env_path:
        path = Path(env_path).expanduser()
        if path.is_file():
            return path.resolve()

    repo_root = Path(__file__).resolve().parent.parent
    candidates.extend(
        [
            repo_root / "weights" / "yolov8m.pt",
            repo_root.parent
            / "CCTV_keyframes_retrieving"
            / "outputs"
            / "model-cache"
            / "yolo"
            / "yolov8m.pt",
        ]
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()

    # Let Ultralytics download yolov8m.pt into local weights/ when not present offline.
    weights_dir = repo_root / "weights"
    weights_dir.mkdir(parents=True, exist_ok=True)
    return str(weights_dir / "yolov8m.pt")


def resolve_device(requested: str = "auto") -> str:
    """Resolve 'auto' | 'cuda' | 'cpu' into a concrete Torch device string."""
    import torch

    choice = (requested or "auto").strip().lower()
    if choice == "auto":
        return "cuda" if torch.cuda.is_available() else "cpu"
    if choice == "cuda":
        if not torch.cuda.is_available():
            raise RuntimeError("CUDA is unavailable on this machine; choose device='cpu'.")
        return "cuda"
    if choice == "cpu":
        return "cpu"
    raise ValueError(f"Invalid device: {requested!r} (expected auto, cuda, or cpu).")


class VehicleTracker:
    """Runs batched YOLOv8 vehicle detection and feeds ordered frames to ByteTrack."""

    def __init__(
        self,
        weights: Path | str | None = None,
        device: str = "auto",
        conf: float = 0.25,
        iou: float = 0.70,
        imgsz: int = 640,
        frame_rate: float = 25.0,
        batch_size: int = 4,
    ) -> None:
        if (
            isinstance(conf, bool)
            or not math.isfinite(float(conf))
            or not (0.0 < float(conf) < 1.0)
        ):
            raise ValueError("Confidence threshold 'conf' must be a finite number in (0, 1).")

        # Keep Ultralytics config inside repo outputs instead of polluting user profile.
        repo_root = Path(__file__).resolve().parent.parent
        ultralytics_dir = repo_root / "outputs" / ".ultralytics"
        ultralytics_dir.mkdir(parents=True, exist_ok=True)
        os.environ.setdefault("YOLO_CONFIG_DIR", str(ultralytics_dir))
        os.environ.setdefault("YOLO_AUTOINSTALL", "false")

        import torch
        from ultralytics import YOLO
        from ultralytics.trackers.byte_tracker import BYTETracker
        from ultralytics.utils import DEFAULT_CFG_DICT, SETTINGS

        SETTINGS.update({"sync": False})
        torch.set_num_threads(2)

        self.device = resolve_device(device)
        self.weights_path = resolve_weights_path(weights)
        self.conf = float(conf)
        self.iou = float(iou)
        self.imgsz = int(imgsz)
        self.batch_size = max(1, min(int(batch_size), 8))
        self.frame_rate = max(1.0, float(frame_rate))

        self._precision_args = (
            {"quantize": 16 if self.device == "cuda" else 32}
            if "quantize" in DEFAULT_CFG_DICT
            else {"half": self.device == "cuda"}
        )

        self.model = YOLO(str(self.weights_path), task="detect")
        self._tracker_cls = BYTETracker
        self._tracker = self._new_tracker()

    def _new_tracker(self):
        cfg = dict(DEFAULT_BYTETRACK_CONFIG)
        low_thresh = min(0.10, self.conf * 0.5)
        cfg["track_high_thresh"] = self.conf
        cfg["new_track_thresh"] = self.conf
        # Keep track_low_thresh slightly below the detector floor so float32 boundary scores pass ByteTrack's strict '>'.
        cfg["track_low_thresh"] = max(0.001, low_thresh - 1e-4)
        # Disable score fusion below 0.20 so valid matches in [conf, 0.20) can pass match_thresh=0.80.
        cfg["fuse_score"] = self.conf >= 0.20
        # Scale buffer to ~1.2 seconds of effective FPS so ByteTrack survives brief occlusions.
        cfg["track_buffer"] = max(5, min(60, round(self.frame_rate * 1.2)))
        return self._tracker_cls(SimpleNamespace(**cfg))

    def reset(self) -> None:
        """Reset ByteTrack state for a new video."""
        self._tracker = self._new_tracker()

    def detect_batch(self, images: Sequence[Image.Image]) -> list:
        """Run batched YOLO detection with automatic CUDA OOM batch downsizing."""
        import torch

        if not images:
            return []

        boxes_list: list = []
        size = min(self.batch_size, len(images))
        offset = 0
        # Use low detector floor so ByteTrack's two-stage matching can rescue tracks.
        det_conf = min(0.10, self.conf * 0.5)

        while offset < len(images):
            chunk = list(images[offset : offset + size])
            try:
                with (
                    torch.inference_mode(),
                    torch.amp.autocast("cuda", enabled=self.device == "cuda"),
                ):
                    results = self.model.predict(
                        source=chunk,
                        device=0 if self.device == "cuda" else "cpu",
                        **self._precision_args,
                        imgsz=self.imgsz,
                        conf=det_conf,
                        iou=self.iou,
                        max_det=300,
                        classes=list(COCO_VEHICLE_CLASSES),
                        batch=len(chunk),
                        stream=False,
                        verbose=False,
                        save=False,
                        rect=False,
                    )
                for res in results:
                    boxes_list.append(res.boxes.cpu().numpy())
                del results
                offset += len(chunk)
            except torch.cuda.OutOfMemoryError:
                torch.cuda.empty_cache()
                if size == 1:
                    raise
                size = max(1, size // 2)

        return boxes_list

    def track_frame(self, image: Image.Image, boxes) -> list[Detection]:
        """Update ByteTrack with one frame's detections and return normalized Detections."""
        tracks = self._tracker.update(boxes)
        width, height = image.size
        detections: list[Detection] = []

        for row in tracks:
            if not np.isfinite(row).all():
                continue
            x1, y1, x2, y2 = row[:4]
            nx1 = float(np.clip(x1 / width, 0.0, 1.0))
            ny1 = float(np.clip(y1 / height, 0.0, 1.0))
            nx2 = float(np.clip(x2 / width, 0.0, 1.0))
            ny2 = float(np.clip(y2 / height, 0.0, 1.0))
            if nx2 <= nx1 or ny2 <= ny1:
                continue

            cls_id = int(row[6])
            label = COCO_VEHICLE_CLASSES.get(cls_id)
            if label is None:
                continue

            detections.append(
                Detection(
                    track_id=int(row[4]),
                    label=label,
                    confidence=float(row[5]),
                    bbox=(nx1, ny1, nx2, ny2),
                    in_roi=False,
                )
            )
        return detections

    def close(self) -> None:
        """Release model and GPU cache."""
        self.model = None
        self._tracker = None
        gc.collect()
        try:
            import torch

            if self.device == "cuda" and torch.cuda.is_available():
                torch.cuda.empty_cache()
        except Exception:
            pass
