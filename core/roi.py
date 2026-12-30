"""ROI geometry, raster union occupancy, and per-class vehicle counting."""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Iterable, Sequence

import cv2
import numpy as np

# COCO vehicle class IDs used by YOLOv8.
COCO_VEHICLE_CLASSES: dict[int, str] = {
    1: "bicycle",
    2: "car",
    3: "motorcycle",
    5: "bus",
    7: "truck",
}

CLASS_ORDER: tuple[str, ...] = ("motorcycle", "car", "truck", "bus", "bicycle")

MAX_POLYGON_VERTICES = 64

CLASS_LABELS: dict[str, str] = {
    "motorcycle": "Motorcycle",
    "car": "Car",
    "truck": "Truck",
    "bus": "Bus",
    "bicycle": "Bicycle",
}

# Backwards-compatible aliases.
CLASS_LABELS_VI = CLASS_LABELS
CLASS_LABELS_ASCII = CLASS_LABELS

# Distinct high-contrast RGB colors per vehicle class.
CLASS_COLORS_RGB: dict[str, tuple[int, int, int]] = {
    "motorcycle": (255, 193, 7),    # Amber / yellow
    "car": (41, 182, 246),          # Sky blue
    "truck": (255, 82, 82),         # Coral red
    "bus": (206, 147, 216),         # Lavender purple
    "bicycle": (102, 187, 106),     # Fresh green
}


@dataclass(frozen=True)
class Detection:
    """Single tracked vehicle observation in normalized [0, 1] coordinates."""

    track_id: int
    label: str
    confidence: float
    bbox: tuple[float, float, float, float]  # (x1, y1, x2, y2) normalized
    in_roi: bool = False


@dataclass(frozen=True)
class FrameMetrics:
    """Computed traffic metrics for one processed video frame."""

    frame_idx: int
    timestamp_sec: float
    occupancy: float  # 0.0 .. 1.0 union area ratio inside ROI
    in_roi_counts: dict[str, int]
    in_roi_total: int
    unique_counts: dict[str, int]
    unique_total: int
    detections: tuple[Detection, ...]


def _segments_intersect(
    a: tuple[float, float],
    b: tuple[float, float],
    c: tuple[float, float],
    d: tuple[float, float],
    eps: float = 1e-9,
) -> bool:
    """Return True if closed 2D segments AB and CD intersect."""
    def orient(p: tuple[float, float], q: tuple[float, float], r: tuple[float, float]) -> float:
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])

    def on_segment(p: tuple[float, float], q: tuple[float, float], r: tuple[float, float]) -> bool:
        return (
            min(p[0], r[0]) - eps <= q[0] <= max(p[0], r[0]) + eps
            and min(p[1], r[1]) - eps <= q[1] <= max(p[1], r[1]) + eps
        )

    o1 = orient(a, b, c)
    o2 = orient(a, b, d)
    o3 = orient(c, d, a)
    o4 = orient(c, d, b)

    if ((o1 > eps and o2 < -eps) or (o1 < -eps and o2 > eps)) and (
        (o3 > eps and o4 < -eps) or (o3 < -eps and o4 > eps)
    ):
        return True
    if abs(o1) <= eps and on_segment(a, c, b):
        return True
    if abs(o2) <= eps and on_segment(a, d, b):
        return True
    if abs(o3) <= eps and on_segment(c, a, d):
        return True
    if abs(o4) <= eps and on_segment(c, b, d):
        return True
    return False


def validate_polygon(points: Sequence[Sequence[float]]) -> list[tuple[float, float]]:
    """Validate a normalized [0, 1] ROI polygon with at least 3 vertices and non-zero area."""
    if isinstance(points, (str, bytes)) or not isinstance(points, Sequence) or len(points) < 3:
        raise ValueError("ROI polygon must have at least 3 vertices.")
    if len(points) > MAX_POLYGON_VERTICES:
        raise ValueError(f"ROI polygon must have at most {MAX_POLYGON_VERTICES} vertices.")
    cleaned: list[tuple[float, float]] = []
    for pt in points:
        if isinstance(pt, (str, bytes)) or not isinstance(pt, Sequence) or len(pt) != 2:
            raise ValueError("Each ROI vertex must contain 2 coordinates [x, y].")
        if isinstance(pt[0], (bool, str, bytes)) or isinstance(pt[1], (bool, str, bytes)):
            raise ValueError("ROI coordinates must be numeric values.")
        x, y = float(pt[0]), float(pt[1])
        if not (math.isfinite(x) and math.isfinite(y)):
            raise ValueError("ROI coordinates must be finite numbers.")
        if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
            raise ValueError("ROI coordinates must be normalized in [0, 1].")
        cleaned.append((x, y))

    # Shoelace area check to reject degenerate collinear polygons.
    area2 = 0.0
    for i, (x1, y1) in enumerate(cleaned):
        x2, y2 = cleaned[(i + 1) % len(cleaned)]
        area2 += x1 * y2 - x2 * y1
    if abs(area2) * 0.5 < 1e-4:
        raise ValueError("ROI polygon area is too small or vertices are collinear.")

    # Reject self-intersecting polygons (non-adjacent edges intersecting).
    n = len(cleaned)
    for i in range(n):
        a, b = cleaned[i], cleaned[(i + 1) % n]
        for j in range(i + 2, n):
            if i == 0 and j == n - 1:
                continue
            c, d = cleaned[j], cleaned[(j + 1) % n]
            if _segments_intersect(a, b, c, d):
                raise ValueError("ROI polygon must not be self-intersecting.")
    return cleaned


def full_frame_polygon() -> list[tuple[float, float]]:
    """Return a full-frame ROI polygon covering the entire image."""
    return [(0.02, 0.02), (0.98, 0.02), (0.98, 0.98), (0.02, 0.98)]


class RasterROI:
    """Bounded raster mask for exact union occupancy and bottom-center ROI inclusion."""

    def __init__(
        self,
        polygon: Sequence[Sequence[float]],
        frame_width: int,
        frame_height: int,
        mask_width: int = 256,
    ) -> None:
        if frame_width <= 0 or frame_height <= 0:
            raise ValueError("Frame dimensions must be positive.")
        self.polygon = validate_polygon(polygon)
        self.frame_width = int(frame_width)
        self.frame_height = int(frame_height)
        self.contour = np.asarray(self.polygon, dtype=np.float32)

        mw = max(32, min(int(mask_width), 1024))
        mh = max(1, round(mw * frame_height / frame_width))
        if mh > 2048:
            raise ValueError("ROI raster aspect ratio exceeds memory bound.")

        self.mask = np.zeros((mh, mw), dtype=np.uint8)
        pts = np.rint(self.contour * [mw - 1, mh - 1]).astype(np.int32)
        cv2.fillPoly(self.mask, [pts], 1)
        self.area = int(self.mask.sum())
        if self.area <= 0:
            raise ValueError("ROI area is too small at the configured mask resolution.")
        self._covered = np.zeros_like(self.mask)

    def contains_bottom_center(self, bbox: Sequence[float]) -> bool:
        """Return True when the vehicle's bottom-center anchor lies inside or on the ROI."""
        if len(bbox) != 4:
            return False
        x1, y1, x2, y2 = bbox
        if not all(math.isfinite(float(v)) for v in (x1, y1, x2, y2)):
            return False
        if x2 <= x1 or y2 <= y1:
            return False
        anchor = (float((x1 + x2) * 0.5), float(y2))
        return cv2.pointPolygonTest(self.contour, anchor, False) >= 0

    def evaluate(
        self, detections: Iterable[Detection]
    ) -> tuple[list[Detection], float]:
        """Mark each detection's ROI membership and compute union occupancy ratio [0, 1]."""
        self._covered.fill(0)
        mh, mw = self.mask.shape
        annotated: list[Detection] = []

        for det in detections:
            x1, y1, x2, y2 = det.bbox
            valid_box = (
                all(math.isfinite(float(v)) for v in (x1, y1, x2, y2))
                and x2 > x1
                and y2 > y1
            )
            in_roi = valid_box and self.contains_bottom_center(det.bbox)
            if in_roi:
                r1 = max(0, min(mh, math.floor(y1 * mh)))
                r2 = max(0, min(mh, math.ceil(y2 * mh)))
                c1 = max(0, min(mw, math.floor(x1 * mw)))
                c2 = max(0, min(mw, math.ceil(x2 * mw)))
                if r2 > r1 and c2 > c1:
                    self._covered[r1:r2, c1:c2] = 1
            annotated.append(
                Detection(
                    track_id=det.track_id,
                    label=det.label,
                    confidence=det.confidence,
                    bbox=det.bbox,
                    in_roi=in_roi,
                )
            )

        occupancy = float(np.count_nonzero(self._covered & self.mask) / self.area)
        return annotated, occupancy


@dataclass
class _TrackHistory:
    entered_roi: bool = False
    label_votes: Counter[str] = field(default_factory=Counter)
    label_conf: dict[str, float] = field(default_factory=lambda: defaultdict(float))

    def record(self, label: str, confidence: float, in_roi: bool) -> None:
        conf = float(confidence)
        if not math.isfinite(conf) or conf < 0.0:
            conf = 0.0
        self.label_votes[label] += 1
        self.label_conf[label] += conf
        if in_roi:
            self.entered_roi = True

    def stable_label(self) -> str:
        """Choose the most frequent class for this track, breaking ties by total confidence."""
        return max(
            self.label_votes,
            key=lambda lbl: (self.label_votes[lbl], self.label_conf[lbl]),
        )


class TrafficCounter:
    """Computes instantaneous ROI counts, stabilized unique cumulative counts, and summary stats."""

    def __init__(self, roi: RasterROI) -> None:
        self.roi = roi
        self._tracks: dict[int, _TrackHistory] = {}
        self.frames_processed: int = 0
        self.occupancy_sum: float = 0.0
        self.peak_occupancy: float = 0.0
        self.peak_in_roi_total: int = 0
        self._timeline_buckets: dict[int, dict[str, float]] = {}

    def update(
        self,
        frame_idx: int,
        timestamp_sec: float,
        raw_detections: Iterable[Detection],
    ) -> FrameMetrics:
        ts = float(timestamp_sec)
        if not math.isfinite(ts):
            ts = 0.0
        vehicle_detections = [d for d in raw_detections if d.label in CLASS_LABELS]
        annotated, occupancy = self.roi.evaluate(vehicle_detections)
        in_roi_counts = {cls: 0 for cls in CLASS_ORDER}

        for det in annotated:
            if det.label not in in_roi_counts:
                continue
            history = self._tracks.setdefault(det.track_id, _TrackHistory())
            history.record(det.label, det.confidence, det.in_roi)
            if det.in_roi:
                in_roi_counts[det.label] += 1

        # Stabilize unique counts across all tracks that have entered the ROI.
        unique_counts = {cls: 0 for cls in CLASS_ORDER}
        for history in self._tracks.values():
            if history.entered_roi and history.label_votes:
                lbl = history.stable_label()
                if lbl in unique_counts:
                    unique_counts[lbl] += 1

        in_roi_total = sum(in_roi_counts.values())
        unique_total = sum(unique_counts.values())

        self.frames_processed += 1
        self.occupancy_sum += occupancy
        self.peak_occupancy = max(self.peak_occupancy, occupancy)
        self.peak_in_roi_total = max(self.peak_in_roi_total, in_roi_total)

        sec_bucket = max(0, int(math.floor(ts)))
        bucket = self._timeline_buckets.setdefault(
            sec_bucket,
            {
                "samples": 0.0,
                "occupancy_sum": 0.0,
                "in_roi_sum": 0.0,
                "unique_total": 0.0,
            },
        )
        bucket["samples"] += 1.0
        bucket["occupancy_sum"] += occupancy
        bucket["in_roi_sum"] += float(in_roi_total)
        bucket["unique_total"] = float(unique_total)

        return FrameMetrics(
            frame_idx=frame_idx,
            timestamp_sec=ts,
            occupancy=occupancy,
            in_roi_counts=in_roi_counts,
            in_roi_total=in_roi_total,
            unique_counts=unique_counts,
            unique_total=unique_total,
            detections=tuple(annotated),
        )

    def summary(self) -> dict:
        """Return aggregate statistics and 1-second timeline for reporting."""
        unique_counts = {cls: 0 for cls in CLASS_ORDER}
        for history in self._tracks.values():
            if history.entered_roi and history.label_votes:
                lbl = history.stable_label()
                if lbl in unique_counts:
                    unique_counts[lbl] += 1

        mean_occupancy = (
            self.occupancy_sum / self.frames_processed if self.frames_processed else 0.0
        )
        timeline = [
            {
                "second": sec,
                "mean_occupancy_pct": round(
                    100.0 * b["occupancy_sum"] / b["samples"], 2
                ),
                "mean_in_roi": round(b["in_roi_sum"] / b["samples"], 2),
                "unique_total": int(b["unique_total"]),
            }
            for sec, b in sorted(self._timeline_buckets.items())
        ]
        return {
            "frames_processed": self.frames_processed,
            "mean_occupancy_pct": round(mean_occupancy * 100.0, 2),
            "peak_occupancy_pct": round(self.peak_occupancy * 100.0, 2),
            "peak_in_roi_total": self.peak_in_roi_total,
            "unique_counts": unique_counts,
            "unique_total": sum(unique_counts.values()),
            "timeline": timeline,
        }
