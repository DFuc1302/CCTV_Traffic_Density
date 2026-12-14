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
        points = data["polygon"] if isinstance(data, dict) else data
        return validate_polygon(points)
    if roi_str:
        points = []
        for pair in roi_str.split(";"):
            pair = pair.strip()
            if not pair:
                continue
            x_s, y_s = pair.split(",")
            points.append((float(x_s.strip()), float(y_s.strip())))
        return validate_polygon(points)
    return full_frame_polygon()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Nhận diện 5 loại phương tiện, đo mật độ ROI và embed kết quả lên video MP4."
    )
    parser.add_argument("--video", required=True, type=Path, help="Đường dẫn video đầu vào.")
    parser.add_argument(
        "--output",
        required=True,
        type=Path,
        help="Đường dẫn file video MP4 output đã embed kết quả.",
    )
    parser.add_argument(
        "--summary",
        type=Path,
        default=None,
        help="Đường dẫn file JSON thống kê (mặc định: cùng tên với --output, đuôi .json).",
    )
    parser.add_argument(
        "--roi",
        type=str,
        default=None,
        help="Đa giác ROI chuẩn hóa dạng 'x1,y1;x2,y2;x3,y3;...' (0..1). Mặc định: toàn khung hình.",
    )
    parser.add_argument(
        "--roi-file",
        type=Path,
        default=None,
        help="File JSON chứa danh sách đỉnh [[x, y], ...] hoặc {\"polygon\": [...]}.",
    )
    parser.add_argument("--weights", type=Path, default=None, help="File weights YOLOv8 (.pt).")
    parser.add_argument(
        "--device",
        choices=("auto", "cuda", "cpu"),
        default="auto",
        help="Thiết bị chạy YOLO (mặc định: auto).",
    )
    parser.add_argument("--conf", type=float, default=0.25, help="Ngưỡng confidence (mặc định: 0.25).")
    parser.add_argument("--start", type=float, default=0.0, help="Giây bắt đầu xử lý.")
    parser.add_argument(
        "--duration",
        type=float,
        default=None,
        help="Thời lượng xử lý (giây). Bỏ trống để xử lý hết video.",
    )
    parser.add_argument(
        "--fps",
        type=float,
        default=None,
        help="Giới hạn FPS lấy mẫu (ví dụ 5 hoặc 10 để nhanh hơn). Bỏ trống = native FPS.",
    )
    parser.add_argument("--width", type=int, default=960, help="Chiều rộng video output (số chẵn).")
    parser.add_argument(
        "--hide-outside",
        action="store_true",
        help="Chỉ vẽ bounding box cho xe nằm trong vùng ROI.",
    )

    args = parser.parse_args(argv)
    polygon = _parse_roi_arg(args.roi, args.roi_file)
    summary_path = args.summary or args.output.with_suffix(".json")

    def on_progress(done: int, total: int, metrics) -> None:
        if done == 1 or done % 25 == 0 or done == total:
            print(
                f"\r[{done}/{total}] t={metrics.timestamp_sec:5.1f}s | "
                f"ROI={metrics.occupancy*100:4.1f}% | "
                f"Trong ROI={metrics.in_roi_total:2d} | "
                f"Đã qua={metrics.unique_total:3d}",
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
