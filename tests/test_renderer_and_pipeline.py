"""Integration tests for frame extraction, HUD rendering, and single-pass MP4 pipeline."""

from __future__ import annotations

import json
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path

import av
from PIL import Image, ImageDraw

from core.pipeline import extract_frame_jpeg, probe_video, process_video
from core.renderer import render_frame
from core.roi import Detection, FrameMetrics


def make_synthetic_video(path: Path, frames: int = 12, fps: int = 6) -> Path:
    with av.open(str(path), mode="w", format="mp4") as container:
        stream = container.add_stream("libx264", rate=fps)
        stream.width = 320
        stream.height = 180
        stream.pix_fmt = "yuv420p"
        stream.time_base = Fraction(1, fps)
        for i in range(frames):
            img = Image.new("RGB", (320, 180), (20, 30, 45))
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


if __name__ == "__main__":
    unittest.main()
