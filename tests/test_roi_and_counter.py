"""Unit tests for ROI geometry, union occupancy, and 5-class vehicle counting."""

from __future__ import annotations

import math
import unittest

from core.roi import (
    CLASS_ORDER,
    Detection,
    RasterROI,
    TrafficCounter,
    validate_polygon,
)


class TestRoiAndCounter(unittest.TestCase):
    def test_validate_polygon_rejects_invalid(self):
        with self.assertRaises(ValueError):
            validate_polygon([(0.1, 0.1), (0.9, 0.1)])  # fewer than 3 vertices
        with self.assertRaises(ValueError):
            validate_polygon([(0.1, 0.5), (0.5, 0.5), (0.9, 0.5)])  # collinear / zero area
        with self.assertRaises(ValueError):
            validate_polygon([(-0.1, 0.1), (0.5, 0.1), (0.5, 0.5)])  # out of [0, 1]

    def test_union_occupancy_prevents_double_counting(self):
        roi = RasterROI([(0.2, 0.2), (0.8, 0.2), (0.8, 0.8), (0.2, 0.8)], 640, 360)
        det1 = Detection(track_id=1, label="car", confidence=0.9, bbox=(0.3, 0.3, 0.6, 0.6))
        det2 = Detection(track_id=2, label="car", confidence=0.85, bbox=(0.3, 0.3, 0.6, 0.6))

        _, occ_one = roi.evaluate([det1])
        annotated_two, occ_two = roi.evaluate([det1, det2])

        self.assertTrue(all(d.in_roi for d in annotated_two))
        self.assertGreater(occ_one, 0.20)
        self.assertLess(occ_one, 0.32)
        self.assertAlmostEqual(occ_two, occ_one, places=6)

    def test_outside_vehicle_excluded_from_roi_count_and_occupancy(self):
        roi = RasterROI([(0.5, 0.5), (0.9, 0.5), (0.9, 0.9), (0.5, 0.9)], 640, 360)
        outside = Detection(
            track_id=10, label="motorcycle", confidence=0.9, bbox=(0.05, 0.05, 0.2, 0.2)
        )
        annotated, occ = roi.evaluate([outside])
        self.assertFalse(annotated[0].in_roi)
        self.assertEqual(occ, 0.0)

    def test_counter_tracks_all_five_classes_and_stabilizes_labels(self):
        roi = RasterROI([(0.1, 0.1), (0.9, 0.1), (0.9, 0.9), (0.1, 0.9)], 640, 360)
        counter = TrafficCounter(roi)

        f0 = counter.update(
            0,
            0.0,
            [
                Detection(1, "motorcycle", 0.90, (0.2, 0.2, 0.3, 0.4)),
                Detection(2, "car", 0.88, (0.3, 0.2, 0.5, 0.5)),
                Detection(3, "truck", 0.85, (0.5, 0.2, 0.7, 0.6)),
                Detection(4, "bus", 0.80, (0.6, 0.2, 0.85, 0.6)),
                Detection(5, "bicycle", 0.75, (0.15, 0.5, 0.25, 0.7)),
            ],
        )
        self.assertEqual(f0.in_roi_total, 5)
        self.assertEqual(f0.unique_total, 5)
        for cls in CLASS_ORDER:
            self.assertEqual(f0.in_roi_counts[cls], 1)
            self.assertEqual(f0.unique_counts[cls], 1)

        # Track 2 flickers briefly to "truck" then back to "car" -> remains 1 "car".
        counter.update(1, 0.5, [Detection(2, "truck", 0.55, (0.32, 0.22, 0.52, 0.52))])
        f2 = counter.update(2, 1.0, [Detection(2, "car", 0.92, (0.35, 0.25, 0.55, 0.55))])

        self.assertEqual(f2.in_roi_total, 1)
        self.assertEqual(f2.in_roi_counts["car"], 1)
        self.assertEqual(f2.unique_total, 5)
        self.assertEqual(f2.unique_counts["car"], 1)
        self.assertEqual(f2.unique_counts["truck"], 1)

        summary = counter.summary()
        self.assertEqual(summary["frames_processed"], 3)
        self.assertEqual(summary["unique_total"], 5)
        self.assertEqual(summary["peak_in_roi_total"], 5)
        self.assertEqual(len(summary["timeline"]), 2)

    def test_validate_polygon_rejects_strings_booleans_and_self_intersection(self):
        with self.assertRaises(ValueError):
            validate_polygon(["01", "10", "11"])  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            validate_polygon([(False, False), (True, False), (True, True)])
        with self.assertRaises(ValueError):
            # Self-intersecting bowtie polygon
            validate_polygon([(0.1, 0.1), (0.9, 0.9), (0.9, 0.1), (0.1, 0.8)])

        # Valid simple concave polygon should remain accepted.
        concave = [(0.1, 0.1), (0.9, 0.1), (0.9, 0.9), (0.5, 0.4), (0.1, 0.9)]
        self.assertEqual(validate_polygon(concave), concave)

    def test_counter_ignores_non_vehicle_labels_for_occupancy(self):
        roi = RasterROI([(0.1, 0.1), (0.9, 0.1), (0.9, 0.9), (0.1, 0.9)], 640, 360)
        counter = TrafficCounter(roi)
        metrics = counter.update(
            0,
            0.0,
            [Detection(1, "person", 0.95, (0.0, 0.0, 1.0, 1.0))],
        )
        self.assertEqual(metrics.occupancy, 0.0)
        self.assertEqual(metrics.in_roi_total, 0)
        self.assertEqual(metrics.unique_total, 0)
        self.assertEqual(len(metrics.detections), 0)

    def test_roi_evaluate_handles_nan_and_inverted_bboxes(self):
        roi = RasterROI([(0.1, 0.1), (0.9, 0.1), (0.9, 0.9), (0.1, 0.9)], 640, 360)
        dets = [
            Detection(1, "car", 0.9, (0.2, float("nan"), 0.5, 0.5)),
            Detection(2, "car", 0.9, (0.6, 0.2, 0.3, 0.5)),  # inverted x1 > x2
            Detection(3, "car", 0.9, (0.2, 0.7, 0.5, 0.3)),  # inverted y1 > y2
        ]
        annotated, occ = roi.evaluate(dets)
        self.assertEqual(occ, 0.0)
        self.assertTrue(all(not d.in_roi for d in annotated))

    def test_validate_polygon_rejects_excess_vertices(self):
        def regular_polygon(n: int) -> list[tuple[float, float]]:
            return [
                (
                    0.5 + 0.4 * math.cos(2.0 * math.pi * i / n),
                    0.5 + 0.4 * math.sin(2.0 * math.pi * i / n),
                )
                for i in range(n)
            ]

        self.assertEqual(len(validate_polygon(regular_polygon(64))), 64)
        with self.assertRaises(ValueError):
            validate_polygon(regular_polygon(65))

    def test_counter_sanitizes_nan_timestamp(self):
        roi = RasterROI([(0.1, 0.1), (0.9, 0.1), (0.9, 0.9), (0.1, 0.9)], 640, 360)
        counter = TrafficCounter(roi)
        metrics = counter.update(
            0,
            float("nan"),
            [Detection(1, "car", 0.9, (0.3, 0.3, 0.5, 0.5))],
        )
        self.assertEqual(metrics.timestamp_sec, 0.0)
        summary = counter.summary()
        self.assertEqual(len(summary["timeline"]), 1)
        self.assertEqual(summary["timeline"][0]["second"], 0)

    def test_track_history_sanitizes_nan_and_negative_confidence(self):
        roi = RasterROI([(0.1, 0.1), (0.9, 0.1), (0.9, 0.9), (0.1, 0.9)], 640, 360)
        counter = TrafficCounter(roi)
        # 1-1 tie: car with NaN confidence must NOT beat truck with 0.9.
        counter.update(0, 0.0, [Detection(1, "car", float("nan"), (0.3, 0.3, 0.5, 0.5))])
        metrics = counter.update(1, 0.5, [Detection(1, "truck", 0.9, (0.3, 0.3, 0.5, 0.5))])
        self.assertEqual(metrics.unique_counts["truck"], 1)
        self.assertEqual(metrics.unique_counts["car"], 0)

        # Negative confidence must be clamped to 0.0 (not penalize later valid votes).
        counter.update(2, 1.0, [Detection(2, "car", 0.2, (0.3, 0.3, 0.5, 0.5))])
        counter.update(3, 1.5, [Detection(2, "bus", -10.0, (0.3, 0.3, 0.5, 0.5))])
        counter.update(4, 2.0, [Detection(2, "bus", 0.5, (0.3, 0.3, 0.5, 0.5))])
        counter.update(5, 2.5, [Detection(2, "car", 0.2, (0.3, 0.3, 0.5, 0.5))])
        summary = counter.summary()
        self.assertEqual(summary["unique_counts"]["bus"], 1)
        self.assertEqual(summary["unique_counts"]["car"], 0)


if __name__ == "__main__":
    unittest.main()
