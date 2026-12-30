"""Single-pass video processing pipeline: Decode -> Track -> ROI Count -> Embed H.264 MP4."""

from __future__ import annotations

import json
import math
import threading
import time
from dataclasses import dataclass
from fractions import Fraction
from io import BytesIO
from pathlib import Path
from typing import Callable, Sequence

import av
import cv2
from PIL import Image

from core.renderer import render_frame
from core.roi import FrameMetrics, RasterROI, TrafficCounter, validate_polygon
from core.tracker import VehicleTracker


@dataclass(frozen=True)
class VideoInfo:
    """Basic metadata probed from a source video file."""

    path: str
    width: int
    height: int
    fps: float
    duration_sec: float
    estimated_frames: int


class CancelledError(RuntimeError):
    """Raised when a running processing job is cancelled by the user."""


def probe_video(path: Path | str) -> VideoInfo:
    """Inspect source video dimensions, FPS, and duration without modifying it."""
    video_path = Path(path)
    if not video_path.is_file():
        raise FileNotFoundError(f"Video not found: {video_path}")

    with av.open(str(video_path), mode="r") as container:
        if not container.streams.video:
            raise ValueError("File does not contain a valid video stream.")
        stream = container.streams.video[0]
        width = int(stream.width or 0)
        height = int(stream.height or 0)
        fps = float(stream.average_rate or stream.guessed_rate or 25.0)
        if not math.isfinite(fps) or fps <= 0:
            fps = 25.0

        duration_sec = 0.0
        if stream.duration is not None and stream.time_base is not None:
            duration_sec = float(stream.duration * stream.time_base)
        elif container.duration is not None:
            duration_sec = float(container.duration / av.time_base)

        if width <= 0 or height <= 0:
            for frame in container.decode(video=0):
                width, height = frame.width, frame.height
                break

        est_frames = int(stream.frames) if stream.frames else round(duration_sec * fps)
        return VideoInfo(
            path=str(video_path),
            width=width,
            height=height,
            fps=round(fps, 3),
            duration_sec=round(max(0.0, duration_sec), 3),
            estimated_frames=max(0, est_frames),
        )


def extract_frame_jpeg(
    path: Path | str,
    second: float = 0.0,
    max_width: int = 960,
    quality: int = 88,
) -> bytes:
    """Extract a single JPEG preview frame at `second` for ROI drawing."""
    if isinstance(max_width, bool) or int(max_width) <= 0:
        raise ValueError("max_width must be a positive integer.")
    video_path = Path(path)
    if not video_path.is_file():
        raise FileNotFoundError(f"Video not found: {video_path}")

    target_sec = max(0.0, float(second))
    chosen: Image.Image | None = None

    # Primary fast path: OpenCV handles raw CCTV .mov seeks cleanly without PyAV InvalidDataError.
    cap = cv2.VideoCapture(str(video_path))
    try:
        if cap.isOpened():
            if target_sec > 0:
                cap.set(cv2.CAP_PROP_POS_MSEC, target_sec * 1000.0)
            ok, bgr = cap.read()
            if not ok and target_sec > 0:
                cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                ok, bgr = cap.read()
            if ok and bgr is not None:
                rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
                chosen = Image.fromarray(rgb)
    finally:
        cap.release()

    # Fallback path: sequential PyAV decode skipping any corrupt packets.
    if chosen is None:
        with av.open(str(video_path), mode="r") as container:
            if not container.streams.video:
                raise ValueError("File does not contain a valid video stream.")
            stream = container.streams.video[0]
            stream.codec_context.thread_count = 2
            origin: int | None = None
            last_img: Image.Image | None = None
            for packet in container.demux(stream):
                if packet.dts is None:
                    continue
                try:
                    frames = packet.decode()
                except av.error.InvalidDataError:
                    continue
                for frame in frames:
                    if frame.pts is not None and frame.time_base is not None:
                        if origin is None:
                            origin = int(frame.pts)
                        stamp = float((int(frame.pts) - origin) * frame.time_base)
                    else:
                        stamp = target_sec
                    img = frame.to_image()
                    if last_img is not None:
                        last_img.close()
                    last_img = img
                    if stamp >= target_sec - 0.05:
                        chosen = img
                        last_img = None
                        break
                if chosen is not None:
                    break
            if chosen is None:
                chosen = last_img

    if chosen is None:
        raise ValueError("Unable to decode any frames from this video.")

    try:
        if chosen.width > max_width:
            nh = max(2, round(chosen.height * max_width / chosen.width))
            resized = chosen.resize((max_width, nh), Image.Resampling.BILINEAR)
            chosen.close()
            chosen = resized
        buf = BytesIO()
        chosen.save(buf, format="JPEG", quality=quality)
        return buf.getvalue()
    finally:
        chosen.close()


def _iter_video_frames(
    video_path: Path,
    start_sec: float,
    duration_sec: float | None,
    target_fps: float | None,
):
    """Yield (frame_idx, timestamp_sec, pts, time_base, PIL.Image) from source video."""
    interval = (1.0 / target_fps) if (target_fps and target_fps > 0) else 0.0
    end_sec = (start_sec + duration_sec) if (duration_sec and duration_sec > 0) else None

    with av.open(str(video_path), mode="r") as container:
        if not container.streams.video:
            raise ValueError("File does not contain a valid video stream.")
        stream = container.streams.video[0]
        stream.codec_context.thread_count = 2

        origin: int | None = None
        base: Fraction | None = None
        deadline = start_sec
        previous_stamp = -1.0

        for ordinal, frame in enumerate(container.decode(video=0)):
            if frame.pts is None or frame.time_base is None:
                continue
            if origin is None:
                origin = int(frame.pts)
                base = Fraction(frame.time_base.numerator, frame.time_base.denominator)
            stamp = float((int(frame.pts) - origin) * base)
            if not math.isfinite(stamp) or stamp <= previous_stamp:
                continue
            previous_stamp = stamp

            if stamp < start_sec - 1e-6:
                continue
            if end_sec is not None and stamp >= end_sec:
                break
            if interval and stamp + 1e-6 < deadline:
                continue
            if interval:
                deadline = (
                    start_sec
                    + (math.floor((stamp - start_sec + 1e-6) / interval) + 1) * interval
                )

            yield (ordinal, stamp, int(frame.pts), base, frame.to_image())


def process_video(
    video_path: Path | str,
    polygon: Sequence[Sequence[float]],
    output_mp4: Path | str,
    *,
    summary_json: Path | str | None = None,
    weights: Path | str | None = None,
    device: str = "auto",
    conf: float = 0.25,
    start_sec: float = 0.0,
    duration_sec: float | None = None,
    target_fps: float | None = None,
    output_width: int = 960,
    show_outside: bool = True,
    batch_size: int = 4,
    progress_cb: Callable[[int, int, FrameMetrics], None] | None = None,
    cancel_event: threading.Event | None = None,
    tracker: VehicleTracker | None = None,
) -> dict:
    """Run single-pass detection, tracking, ROI density measurement, and MP4 embedding."""
    if (
        isinstance(start_sec, bool)
        or not math.isfinite(float(start_sec))
        or float(start_sec) < 0.0
    ):
        raise ValueError("start_sec must be a finite number >= 0.")
    if duration_sec is not None and (
        isinstance(duration_sec, bool)
        or not math.isfinite(float(duration_sec))
        or float(duration_sec) <= 0.0
    ):
        raise ValueError("duration_sec must be a finite number > 0.")
    if target_fps is not None and (
        isinstance(target_fps, bool)
        or not math.isfinite(float(target_fps))
        or float(target_fps) <= 0.0
    ):
        raise ValueError("target_fps must be a finite number > 0.")
    if isinstance(output_width, bool) or int(output_width) <= 0:
        raise ValueError("output_width must be a positive integer.")

    source = Path(video_path)
    output_path = Path(output_mp4)
    if summary_json is not None and Path(summary_json).resolve() == output_path.resolve():
        raise ValueError("summary_json path must not match output_mp4.")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    clean_polygon = validate_polygon(polygon)

    info = probe_video(source)
    start = float(start_sec)
    effective_duration = (
        float(duration_sec)
        if duration_sec is not None
        else max(0.0, info.duration_sec - start)
    )
    eff_fps = float(target_fps) if target_fps is not None else info.fps
    estimated_total = max(1, round(effective_duration * min(eff_fps, info.fps)))

    owns_tracker = tracker is None
    active_tracker = tracker or VehicleTracker(
        weights=weights,
        device=device,
        conf=conf,
        frame_rate=min(eff_fps, info.fps),
        batch_size=batch_size,
    )
    if not owns_tracker and hasattr(active_tracker, "reset"):
        active_tracker.reset()

    roi_engine = RasterROI(clean_polygon, info.width, info.height)
    counter = TrafficCounter(roi_engine)

    t0 = time.perf_counter()
    tmp_mp4 = output_path.with_suffix(".tmp.mp4")
    if tmp_mp4.exists():
        tmp_mp4.unlink()

    written = 0
    first_pts: int | None = None
    out_stream = None
    out_base: Fraction | None = None

    try:
        with av.open(
            str(tmp_mp4),
            mode="w",
            format="mp4",
            options={"movflags": "+faststart"},
        ) as out_container:
            pending: list[tuple[int, float, int, Fraction, Image.Image]] = []

            def flush_batch() -> None:
                nonlocal written, first_pts, out_stream, out_base
                if not pending:
                    return
                if cancel_event is not None and cancel_event.is_set():
                    raise CancelledError("Job cancelled by user.")

                imgs = [item[4] for item in pending]
                boxes_batch = active_tracker.detect_batch(imgs)

                for (ordinal, stamp, pts, base, img), boxes in zip(pending, boxes_batch):
                    if cancel_event is not None and cancel_event.is_set():
                        raise CancelledError("Job cancelled by user.")
                    raw_dets = active_tracker.track_frame(img, boxes)
                    metrics = counter.update(ordinal, stamp, raw_dets)
                    annotated = render_frame(
                        img,
                        clean_polygon,
                        metrics,
                        target_width=output_width,
                        show_outside=show_outside,
                    )
                    try:
                        if out_stream is None:
                            first_pts = pts
                            out_base = base
                            rate = max(1, round(min(eff_fps, info.fps)))
                            out_stream = out_container.add_stream("libx264", rate=rate)
                            out_stream.width, out_stream.height = annotated.size
                            out_stream.pix_fmt = "yuv420p"
                            out_stream.time_base = out_base
                            out_stream.codec_context.time_base = out_base
                            out_stream.codec_context.thread_count = 2
                            out_stream.options = {"preset": "veryfast", "crf": "23"}

                        vframe = av.VideoFrame.from_image(annotated)
                        vframe.pts = max(0, pts - (first_pts or 0))
                        vframe.time_base = out_base
                        for packet in out_stream.encode(vframe):
                            out_container.mux(packet)
                        written += 1
                    finally:
                        annotated.close()

                    if progress_cb is not None:
                        progress_cb(written, max(written, estimated_total), metrics)

                for item in pending:
                    item[4].close()
                pending.clear()

            try:
                for item in _iter_video_frames(source, start, duration_sec, target_fps):
                    pending.append(item)
                    if len(pending) >= active_tracker.batch_size:
                        flush_batch()
                flush_batch()
            finally:
                for item in pending:
                    item[4].close()
                pending.clear()

            if out_stream is None or written == 0:
                raise ValueError("No frames were processed within the selected time range.")

            for packet in out_stream.encode():
                out_container.mux(packet)

        tmp_mp4.replace(output_path)
    except Exception:
        if tmp_mp4.exists():
            try:
                tmp_mp4.unlink()
            except OSError:
                pass
        raise
    finally:
        if owns_tracker:
            active_tracker.close()

    elapsed = round(time.perf_counter() - t0, 2)
    report = {
        "source_video": source.name,
        "output_video": output_path.name,
        "device": active_tracker.device,
        "weights": str(active_tracker.weights_path),
        "start_sec": start,
        "duration_sec": duration_sec,
        "target_fps": target_fps,
        "output_width": out_stream.width,
        "roi_polygon": [[round(x, 5), round(y, 5)] for x, y in clean_polygon],
        "elapsed_sec": elapsed,
        "processing_fps": round(written / elapsed, 2) if elapsed > 0 else 0.0,
        **counter.summary(),
    }

    if summary_json is not None:
        summary_path = Path(summary_json)
        summary_path.parent.mkdir(parents=True, exist_ok=True)
        summary_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    return report
