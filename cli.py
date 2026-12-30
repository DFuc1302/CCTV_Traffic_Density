"""CLI entry point for ROI-based vehicle counting, density analysis, and video embedding."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from core.pipeline import process_video
from core.roi import full_frame_polygon, validate_polygon


def _parse_roi_arg(roi_str: str | None, roi_file: Path | None) -> list[tuple[float, float]]:
    if roi_file is not None:
        data = json.loads(roi_file.read_text(encoding="utf-8-sig"))
        if isinstance(data, dict):
            if "polygon" not in data:
                raise ValueError("ROI JSON object must contain a 'polygon' key.")
            points = data["polygon"]
        else:
            points = data
        return validate_polygon(points)
    if roi_str:
        points = []
        for pair in roi_str.split(";"):
            pair = pair.strip()
            if not pair:
                continue
            parts = [p.strip() for p in pair.split(",")]
            if len(parts) != 2:
                raise ValueError(
                    f"Invalid ROI vertex {pair!r}; expected 'x,y' coordinates."
                )
            try:
                x, y = float(parts[0]), float(parts[1])
            except ValueError as exc:
                raise ValueError(
                    f"Invalid ROI vertex {pair!r}; coordinates must be numeric values."
                ) from exc
            points.append((x, y))
        return validate_polygon(points)
    return full_frame_polygon()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Detect 5 vehicle classes, measure ROI traffic density, and embed results into MP4 video."
    )
    parser.add_argument("--video", required=True, type=Path, help="Input video file path.")
    parser.add_argument(
        "--output",
        required=True,
        type=Path,
        help="Output embedded MP4 video file path.",
    )
    parser.add_argument(
        "--summary",
        type=Path,
        default=None,
        help="JSON statistics report path (default: same stem as --output with .json extension).",
    )
    roi_group = parser.add_mutually_exclusive_group()
    roi_group.add_argument(
        "--roi",
        type=str,
        default=None,
        help="Normalized ROI polygon as 'x1,y1;x2,y2;x3,y3;...' (0..1). Default: full frame.",
    )
    roi_group.add_argument(
        "--roi-file",
        type=Path,
        default=None,
        help="JSON file containing polygon vertices [[x, y], ...] or {\"polygon\": [...]}.",
    )
    parser.add_argument("--weights", type=Path, default=None, help="YOLOv8 weights file (.pt).")
    parser.add_argument(
        "--device",
        choices=("auto", "cuda", "cpu"),
        default="auto",
        help="Inference device for YOLO (default: auto).",
    )
    parser.add_argument("--conf", type=float, default=0.25, help="Confidence threshold (default: 0.25).")
    parser.add_argument("--start", type=float, default=0.0, help="Start timestamp in seconds.")
    parser.add_argument(
        "--duration",
        type=float,
        default=None,
        help="Processing duration in seconds. Leave empty to process the full video.",
    )
    parser.add_argument(
        "--fps",
        type=float,
        default=None,
        help="Optional target sampling FPS (e.g. 5 or 10 for faster processing). Default: native FPS.",
    )
    parser.add_argument("--width", type=int, default=960, help="Output video width (even integer).")
    parser.add_argument(
        "--hide-outside",
        action="store_true",
        help="Only draw bounding boxes for vehicles inside the ROI.",
    )

    args = parser.parse_args(argv)
    polygon = _parse_roi_arg(args.roi, args.roi_file)
    if args.summary is not None:
        summary_path = args.summary
    elif args.output.suffix.lower() == ".json":
        summary_path = args.output.with_name(args.output.stem + ".summary.json")
    else:
        summary_path = args.output.with_suffix(".json")

    def on_progress(done: int, total: int, metrics) -> None:
        if done == 1 or done % 25 == 0 or done == total:
            print(
                f"\r[{done}/{total}] t={metrics.timestamp_sec:5.1f}s | "
                f"ROI={metrics.occupancy*100:4.1f}% | "
                f"In ROI={metrics.in_roi_total:2d} | "
                f"Passed={metrics.unique_total:3d}",
                end="",
                flush=True,
            )

    report = process_video(
        video_path=args.video,
        polygon=polygon,
        output_mp4=args.output,
        summary_json=summary_path,
        weights=args.weights,
        device=args.device,
        conf=args.conf,
        start_sec=args.start,
        duration_sec=args.duration,
        target_fps=args.fps,
        output_width=args.width,
        show_outside=not args.hide_outside,
        progress_cb=on_progress,
    )
    print()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
