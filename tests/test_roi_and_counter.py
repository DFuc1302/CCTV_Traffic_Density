"""Unit tests for ROI geometry, union occupancy, and 5-class vehicle counting."""

from __future__ import annotations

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


if __name__ == "__main__":
    unittest.main()
