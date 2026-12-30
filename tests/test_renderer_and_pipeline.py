"""Integration tests for frame extraction, HUD rendering, and single-pass MP4 pipeline."""

from __future__ import annotations

import json
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path
from unittest.mock import patch

import av
import numpy as np
from PIL import Image, ImageDraw
from ultralytics.engine.results import Boxes
from ultralytics.trackers.byte_tracker import BYTETracker

import cli
from core.pipeline import extract_frame_jpeg, probe_video, process_video
from core.renderer import _format_timestamp, render_frame
from core.roi import Detection, FrameMetrics
from core.tracker import VehicleTracker


def make_synthetic_video(
    path: Path, frames: int = 12, fps: int = 6, width: int = 320, height: int = 180
) -> Path:
    with av.open(str(path), mode="w", format="mp4") as container:
        stream = container.add_stream("libx264", rate=fps)
        stream.width = width
        stream.height = height
        stream.pix_fmt = "yuv420p"
        stream.time_base = Fraction(1, fps)
        for i in range(frames):
            img = Image.new("RGB", (width, height), (20, 30, 45))
            draw = ImageDraw.Draw(img)
            x = 20 + i * 18
            draw.rectangle((x, 70, x + 50, 120), fill=(255, 200, 0))
            vf = av.VideoFrame.from_image(img)
            vf.pts = i
            vf.time_base = Fraction(1, fps)
            for pkt in stream.encode(vf):
                container.mux(pkt)
        for pkt in stream.encode():
            container.mux(pkt)
    return path


class _FakeTracker:
    device = "cpu"
    weights_path = "fake.pt"
    batch_size = 4

    def detect_batch(self, images):
        return [None for _ in images]

    def track_frame(self, image, boxes):
        return [
            Detection(1, "motorcycle", 0.91, (0.25, 0.35, 0.45, 0.70)),
            Detection(2, "car", 0.89, (0.50, 0.35, 0.78, 0.75)),
            Detection(3, "truck", 0.80, (0.02, 0.05, 0.12, 0.18)),  # outside ROI
        ]

    def close(self):
        pass


class TestRendererAndPipeline(unittest.TestCase):
    def test_probe_and_extract_frame(self):
        with tempfile.TemporaryDirectory() as td:
            src = make_synthetic_video(Path(td) / "sample.mp4")
            info = probe_video(src)
            self.assertEqual(info.width, 320)
            self.assertEqual(info.height, 180)
            self.assertGreater(info.duration_sec, 0)

            jpeg = extract_frame_jpeg(src, second=0.5)
            self.assertTrue(jpeg.startswith(b"\xff\xd8"))

    def test_render_frame_produces_valid_rgb(self):
        img = Image.new("RGB", (640, 360), (40, 40, 40))
        metrics = FrameMetrics(
            frame_idx=0,
            timestamp_sec=1.5,
            occupancy=0.33,
            in_roi_counts={"motorcycle": 2, "car": 1, "truck": 0, "bus": 0, "bicycle": 0},
            in_roi_total=3,
            unique_counts={"motorcycle": 4, "car": 2, "truck": 1, "bus": 0, "bicycle": 0},
            unique_total=7,
            detections=(
                Detection(1, "motorcycle", 0.9, (0.2, 0.4, 0.35, 0.7), in_roi=True),
                Detection(2, "car", 0.85, (0.05, 0.05, 0.15, 0.15), in_roi=False),
            ),
        )
        out = render_frame(
            img,
            [(0.15, 0.3), (0.85, 0.3), (0.9, 0.9), (0.1, 0.9)],
            metrics,
            target_width=640,
            show_outside=True,
        )
        self.assertEqual(out.size, (640, 360))
        self.assertEqual(out.mode, "RGB")

    def test_single_pass_pipeline_end_to_end(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = make_synthetic_video(root / "input.mp4", frames=10, fps=5)
            out_mp4 = root / "out.mp4"
            out_json = root / "out.json"

            report = process_video(
                video_path=src,
                polygon=[(0.2, 0.25), (0.85, 0.25), (0.85, 0.85), (0.2, 0.85)],
                output_mp4=out_mp4,
                summary_json=out_json,
                output_width=320,
                tracker=_FakeTracker(),
            )

            self.assertTrue(out_mp4.is_file())
            self.assertTrue(out_json.is_file())
            self.assertEqual(report["frames_processed"], 10)
            self.assertEqual(report["unique_counts"]["motorcycle"], 1)
            self.assertEqual(report["unique_counts"]["car"], 1)
            self.assertEqual(report["unique_counts"]["truck"], 0)
            self.assertEqual(report["unique_total"], 2)
            self.assertGreater(report["mean_occupancy_pct"], 0)

            saved = json.loads(out_json.read_text(encoding="utf-8"))
            self.assertEqual(saved["unique_total"], 2)

            with av.open(str(out_mp4)) as container:
                decoded_count = sum(1 for _ in container.decode(video=0))
            self.assertEqual(decoded_count, 10)

    def test_process_video_resets_reused_tracker(self):
        class _ResettableTracker(_FakeTracker):
            def __init__(self):
                self.reset_calls = 0

            def reset(self):
                self.reset_calls += 1

        tracker = _ResettableTracker()
        poly = [(0.2, 0.25), (0.85, 0.25), (0.85, 0.85), (0.2, 0.85)]
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = make_synthetic_video(root / "input.mp4", frames=6, fps=6)
            process_video(src, poly, root / "out1.mp4", output_width=320, tracker=tracker)
            process_video(src, poly, root / "out2.mp4", output_width=320, tracker=tracker)
        self.assertEqual(tracker.reset_calls, 2)

    def test_tracker_conf_thresholds_and_validation(self):
        # High conf (0.80) and low conf (0.05) must not be clamped to [0.15, 0.50].
        for conf, expected_low in ((0.80, 0.10), (0.05, 0.025)):
            vt = object.__new__(VehicleTracker)
            vt.conf = conf
            vt.frame_rate = 25.0
            vt._tracker_cls = lambda ns: ns
            cfg = vt._new_tracker()
            self.assertAlmostEqual(cfg.track_high_thresh, conf)
            self.assertAlmostEqual(cfg.new_track_thresh, conf)
            self.assertAlmostEqual(cfg.track_low_thresh, max(0.001, expected_low - 1e-4))
            self.assertIs(cfg.fuse_score, conf >= 0.20)

        for bad_conf in (0.0, 1.0, -0.2, 1.5, float("nan")):
            with self.assertRaises(ValueError):
                VehicleTracker(conf=bad_conf)

    def test_setup_windows_script_safe_weights_and_exit_checks(self):
        script_path = Path(__file__).resolve().parent.parent / "scripts" / "Setup-Windows.ps1"
        content = script_path.read_text(encoding="utf-8")
        self.assertNotIn("YOLO(r'$LocalWeights')", content)
        self.assertIn("sys.argv[1]", content)
        self.assertIn("$LASTEXITCODE", content)

    def test_summary_json_collision_guard_and_cli_default(self):
        poly = [(0.2, 0.25), (0.85, 0.25), (0.85, 0.85), (0.2, 0.85)]
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = make_synthetic_video(root / "input.mp4", frames=4, fps=4)
            same_path = root / "output.json"
            with self.assertRaises(ValueError):
                process_video(
                    src,
                    poly,
                    same_path,
                    summary_json=same_path,
                    output_width=320,
                    tracker=_FakeTracker(),
                )

            captured = {}

            def _fake_process_video(**kwargs):
                captured.update(kwargs)
                return {"ok": True}

            with patch.object(cli, "process_video", side_effect=_fake_process_video):
                rc = cli.main(["--video", str(src), "--output", str(root / "clip.json")])
            self.assertEqual(rc, 0)
            self.assertNotEqual(
                Path(captured["summary_json"]).resolve(),
                Path(captured["output_mp4"]).resolve(),
            )
            self.assertEqual(Path(captured["summary_json"]).name, "clip.summary.json")

    def test_process_video_validates_time_and_fps_arguments(self):
        poly = [(0.2, 0.25), (0.85, 0.25), (0.85, 0.85), (0.2, 0.85)]
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = make_synthetic_video(root / "input.mp4", frames=4, fps=4)
            out = root / "out.mp4"
            bad_kwargs_list = [
                {"start_sec": -1.0},
                {"start_sec": float("nan")},
                {"duration_sec": 0.0},
                {"duration_sec": -2.0},
                {"duration_sec": float("inf")},
                {"target_fps": 0.0},
                {"target_fps": -5.0},
                {"target_fps": float("nan")},
            ]
            for bad_kwargs in bad_kwargs_list:
                with self.assertRaises(ValueError, msg=f"Expected ValueError for {bad_kwargs}"):
                    process_video(src, poly, out, tracker=_FakeTracker(), **bad_kwargs)

    def test_render_frame_handles_nan_occupancy_and_invalid_bboxes(self):
        img = Image.new("RGB", (640, 360), (40, 40, 40))
        metrics = FrameMetrics(
            frame_idx=0,
            timestamp_sec=1.0,
            occupancy=float("nan"),
            in_roi_counts={"motorcycle": 0, "car": 0, "truck": 0, "bus": 0, "bicycle": 0},
            in_roi_total=0,
            unique_counts={"motorcycle": 0, "car": 0, "truck": 0, "bus": 0, "bicycle": 0},
            unique_total=0,
            detections=(
                Detection(1, "car", 0.9, (0.2, float("nan"), 0.4, 0.6), in_roi=True),
                Detection(2, "car", 0.8, (0.7, 0.2, 0.3, 0.6), in_roi=False),
            ),
        )
        out = render_frame(
            img,
            [(0.15, 0.3), (0.85, 0.3), (0.9, 0.9), (0.1, 0.9)],
            metrics,
            target_width=640,
            show_outside=True,
        )
        self.assertEqual(out.size, (640, 360))
        self.assertEqual(out.mode, "RGB")

    def test_format_timestamp_rounding_and_clamping(self):
        self.assertEqual(_format_timestamp(59.96), "01:00.0")
        self.assertEqual(_format_timestamp(-1.0), "00:00.0")
        self.assertEqual(_format_timestamp(float("nan")), "00:00.0")
        self.assertEqual(_format_timestamp(1.5), "00:01.5")

    def test_cli_parse_roi_missing_polygon_key_and_extract_frame_max_width(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            roi_file = root / "bad_roi.json"
            roi_file.write_text(json.dumps({"not_polygon": []}), encoding="utf-8")
            with self.assertRaises(ValueError):
                cli._parse_roi_arg(None, roi_file)

            src = make_synthetic_video(root / "sample.mp4", frames=4, fps=4)
            with self.assertRaises(ValueError):
                extract_frame_jpeg(src, max_width=0)
            with self.assertRaises(ValueError):
                extract_frame_jpeg(src, max_width=-100)

    def test_bytetrack_keeps_active_tracks_below_020_when_conf_is_low(self):
        cases = (
            (0.05, (0.06, 0.10, 0.15, 0.18, 0.20)),
            # For conf=0.15, low_thresh=0.075, so 0.06 is intentionally below det_conf/track_low_thresh.
            (0.15, (0.10, 0.15, 0.18, 0.20)),
        )
        for conf, scores in cases:
            for score in scores:
                vt = object.__new__(VehicleTracker)
                vt.conf = conf
                vt.frame_rate = 25.0
                vt._tracker_cls = BYTETracker
                tracker = vt._new_tracker()

                frame1 = Boxes(
                    np.array([[100, 100, 200, 200, 0.80, 2]], dtype=np.float32),
                    (360, 640),
                )
                frame2 = Boxes(
                    np.array([[102, 100, 202, 200, score, 2]], dtype=np.float32),
                    (360, 640),
                )
                r1 = tracker.update(frame1)
                r2 = tracker.update(frame2)
                self.assertEqual(len(r1), 1, msg=f"conf={conf}, score={score}")
                self.assertEqual(len(r2), 1, msg=f"conf={conf}, score={score}")
                self.assertEqual(
                    int(r2[0][4]), int(r1[0][4]), msg=f"conf={conf}, score={score}"
                )

    def test_bytetrack_float32_low_thresh_boundary_not_dropped(self):
        for conf, low_thresh in ((0.05, 0.025), (0.25, 0.10)):
            vt = object.__new__(VehicleTracker)
            vt.conf = conf
            vt.frame_rate = 25.0
            vt._tracker_cls = BYTETracker
            tracker = vt._new_tracker()

            frame1 = Boxes(
                np.array([[100, 100, 200, 200, 0.80, 2]], dtype=np.float32),
                (360, 640),
            )
            frame2 = Boxes(
                np.array(
                    [[102, 100, 202, 200, np.float32(low_thresh), 2]],
                    dtype=np.float32,
                ),
                (360, 640),
            )
            r1 = tracker.update(frame1)
            r2 = tracker.update(frame2)
            self.assertEqual(len(r1), 1, msg=f"conf={conf}, low={low_thresh}")
            self.assertEqual(len(r2), 1, msg=f"conf={conf}, low={low_thresh}")
            self.assertEqual(
                int(r2[0][4]), int(r1[0][4]), msg=f"conf={conf}, low={low_thresh}"
            )

    def test_process_video_validates_output_width_and_reports_actual_width(self):
        poly = [(0.2, 0.25), (0.85, 0.25), (0.85, 0.85), (0.2, 0.85)]
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = make_synthetic_video(
                root / "input_640.mp4", frames=4, fps=4, width=640, height=360
            )
            for bad_width in (0, -100, True):
                with self.assertRaises(ValueError, msg=f"output_width={bad_width!r}"):
                    process_video(
                        src,
                        poly,
                        root / "bad.mp4",
                        output_width=bad_width,
                        tracker=_FakeTracker(),
                    )

            for requested, expected in ((501, 500), (1280, 640)):
                out_mp4 = root / f"out_{requested}.mp4"
                report = process_video(
                    src,
                    poly,
                    out_mp4,
                    output_width=requested,
                    tracker=_FakeTracker(),
                )
                self.assertEqual(report["output_width"], expected)
                with av.open(str(out_mp4)) as container:
                    self.assertEqual(container.streams.video[0].width, expected)

    def test_cli_roi_mutual_exclusion_and_malformed_roi(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            roi_file = root / "roi.json"
            roi_file.write_text(
                json.dumps([[0.1, 0.1], [0.9, 0.1], [0.9, 0.9], [0.1, 0.9]]),
                encoding="utf-8",
            )
            with self.assertRaises(SystemExit) as cm:
                cli.main(
                    [
                        "--video",
                        str(root / "v.mp4"),
                        "--output",
                        str(root / "o.mp4"),
                        "--roi",
                        "0.1,0.1;0.9,0.1;0.9,0.9",
                        "--roi-file",
                        str(roi_file),
                    ]
                )
            self.assertNotEqual(cm.exception.code, 0)

        for bad_roi in ("0.1,0.2,0.3", "abc", "0.1,0.2;bad,0.3;0.4,0.5"):
            with self.assertRaises(ValueError, msg=f"roi={bad_roi!r}") as cm:
                cli._parse_roi_arg(bad_roi, None)
            msg = str(cm.exception).lower()
            self.assertNotIn("values to unpack", msg)
            self.assertNotIn("could not convert string to float", msg)


if __name__ == "__main__":
    unittest.main()
