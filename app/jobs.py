"""Single-worker background job manager and read-only Demo_Data / upload catalog."""

from __future__ import annotations

import json
import math
import os
import re
import threading
import time
import uuid
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.pipeline import CancelledError, VideoInfo, probe_video, process_video
from core.roi import FrameMetrics, validate_polygon

ALLOWED_VIDEO_EXTS = frozenset({".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v"})
VALID_DEVICES = frozenset({"auto", "cuda", "cpu"})
MAX_UPLOAD_BYTES = 1024 * 1024 * 1024  # 1 GiB
SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _is_valid_entry_name(name: str) -> bool:
    if not name or name in {".", ".."}:
        return False
    if name != name.strip() or name.endswith(".") or ":" in name:
        return False
    if "/" in name or "\\" in name or Path(name).name != name:
        return False
    return True


def _validate_finite_float(name: str, value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite number.")
    parsed = float(value)
    if not math.isfinite(parsed):
        raise ValueError(f"{name} must be a finite number.")
    return parsed


class UploadTooLargeError(ValueError):
    """Raised when an uploaded stream exceeds MAX_UPLOAD_BYTES."""


def sanitize_filename(name: str) -> str:
    base = Path(name).name.strip()
    cleaned = SAFE_NAME_RE.sub("_", base).strip("._")
    if not cleaned:
        raise ValueError("Invalid video filename.")
    ext = Path(cleaned).suffix.lower()
    if ext not in ALLOWED_VIDEO_EXTS:
        raise ValueError(
            f"Unsupported format '{ext or 'none'}'. Supported: {', '.join(sorted(ALLOWED_VIDEO_EXTS))}."
        )
    max_stem = max(1, 120 - len(ext))
    stem = Path(cleaned).stem[:max_stem].strip("._")
    if not stem:
        raise ValueError("Invalid video filename.")
    return f"{stem}{ext}"


class JobManager:
    """Manages source videos (Demo_Data read-only + uploads) and sequential GPU/CPU jobs."""

    def __init__(
        self,
        outputs_dir: Path | str | None = None,
        demo_dir: Path | str | None = None,
    ) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        self.outputs_dir = Path(outputs_dir or (repo_root / "outputs")).resolve()
        self.uploads_dir = self.outputs_dir / "uploads"
        self.jobs_dir = self.outputs_dir / "jobs"
        self.uploads_dir.mkdir(parents=True, exist_ok=True)
        self.jobs_dir.mkdir(parents=True, exist_ok=True)

        env_demo = os.getenv("DEMO_DATA_DIR", "").strip()
        default_demo = repo_root.parent / "Demo_Data"
        self.demo_dir = Path(demo_dir or env_demo or default_demo).resolve()

        self._lock = threading.Lock()
        self._jobs: dict[str, dict[str, Any]] = {}
        self._active_job_id: str | None = None
        self._cancel_event: threading.Event | None = None
        self._worker: threading.Thread | None = None
        self._probe_cache: dict[str, tuple[float, int, VideoInfo]] = {}

        self._load_existing_jobs()

    def _load_existing_jobs(self) -> None:
        for meta_file in sorted(self.jobs_dir.glob("*/job.json")):
            try:
                folder_id = meta_file.parent.name
                data = json.loads(meta_file.read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    continue
                stored_id = data.get("job_id")
                if stored_id is not None and str(stored_id) != folder_id:
                    continue
                data["job_id"] = folder_id
                if data.get("status") in {"queued", "running"}:
                    data["status"] = "interrupted"
                    data["error"] = "Server restarted before the job completed."
                    self._safe_persist_job(data)
                self._jobs[folder_id] = data
            except Exception:
                continue

    def _persist_job(self, job: dict[str, Any]) -> None:
        payload = json.dumps(job, ensure_ascii=False, indent=2, allow_nan=False)
        job_folder = self.jobs_dir / job["job_id"]
        job_folder.mkdir(parents=True, exist_ok=True)
        tmp = job_folder / "job.json.tmp"
        tmp.write_text(payload, encoding="utf-8")
        tmp.replace(job_folder / "job.json")

    def _safe_persist_job(self, job: dict[str, Any]) -> None:
        try:
            self._persist_job(job)
        except OSError:
            pass

    def _cached_probe(self, path: Path) -> VideoInfo | None:
        try:
            st = path.stat()
            key = str(path.resolve())
            cached = self._probe_cache.get(key)
            if cached and cached[0] == st.st_mtime and cached[1] == st.st_size:
                return cached[2]
            info = probe_video(path)
            self._probe_cache[key] = (st.st_mtime, st.st_size, info)
            return info
        except Exception:
            return None

    def list_videos(self) -> list[dict[str, Any]]:
        """List read-only Demo_Data videos and user-uploaded videos."""
        items: list[dict[str, Any]] = []

        if self.demo_dir.is_dir():
            for path in sorted(self.demo_dir.iterdir()):
                if path.suffix.lower() not in ALLOWED_VIDEO_EXTS:
                    continue
                try:
                    if not path.is_file():
                        continue
                    size_bytes = path.stat().st_size
                except OSError:
                    continue
                info = self._cached_probe(path)
                if info is None:
                    continue
                items.append(
                    {
                        "video_key": f"demo/{path.name}",
                        "name": path.name,
                        "source": "demo",
                        "size_mb": round(size_bytes / (1024 * 1024), 1),
                        **asdict(info),
                    }
                )

        if self.uploads_dir.is_dir():
            upload_entries: list[tuple[float, int, Path]] = []
            for path in self.uploads_dir.iterdir():
                if path.suffix.lower() not in ALLOWED_VIDEO_EXTS:
                    continue
                try:
                    if not path.is_file():
                        continue
                    st = path.stat()
                except OSError:
                    continue
                upload_entries.append((st.st_mtime, st.st_size, path))

            upload_entries.sort(key=lambda entry: entry[0], reverse=True)
            for _mtime, size_bytes, path in upload_entries:
                info = self._cached_probe(path)
                if info is None:
                    continue
                items.append(
                    {
                        "video_key": f"upload/{path.name}",
                        "name": path.name,
                        "source": "upload",
                        "size_mb": round(size_bytes / (1024 * 1024), 1),
                        **asdict(info),
                    }
                )
        return items

    def resolve_video_path(self, video_key: str) -> Path:
        """Resolve a 'demo/<name>' or 'upload/<name>' key safely without path traversal."""
        if "/" not in video_key:
            raise FileNotFoundError("Invalid video key.")
        prefix, name = video_key.split("/", 1)
        if not _is_valid_entry_name(name):
            raise ValueError("Invalid filename.")

        if prefix == "demo":
            root = self.demo_dir
        elif prefix == "upload":
            root = self.uploads_dir
        else:
            raise ValueError("Invalid video source.")

        if Path(name).suffix.lower() not in ALLOWED_VIDEO_EXTS:
            raise FileNotFoundError(f"Video not found: {video_key}")

        target = (root / name).resolve()
        if (
            target.parent != root.resolve()
            or target.name != name
            or target.suffix.lower() not in ALLOWED_VIDEO_EXTS
            or not target.is_file()
        ):
            raise FileNotFoundError(f"Video not found: {video_key}")
        return target

    def _prepare_upload_paths(self, filename: str) -> tuple[Path, Path]:
        cleaned = sanitize_filename(filename)
        stem = Path(cleaned).stem
        ext = Path(cleaned).suffix.lower()
        unique_name = f"{stem}_{uuid.uuid4().hex[:12]}{ext}"
        target = (self.uploads_dir / unique_name).resolve()
        tmp = target.with_suffix(ext + ".part")
        return target, tmp

    def _open_upload_target(self, filename: str):
        for _ in range(16):
            target, tmp = self._prepare_upload_paths(filename)
            if target.exists():
                continue
            try:
                handle = tmp.open("xb")
            except FileExistsError:
                continue
            return target, tmp, handle
        raise RuntimeError("Unable to allocate a unique upload filename.")

    def _probe_uploaded_file(self, target: Path, written: int) -> dict[str, Any]:
        info = probe_video(target)
        st = target.stat()
        self._probe_cache[str(target)] = (st.st_mtime, st.st_size, info)
        return {
            "video_key": f"upload/{target.name}",
            "name": target.name,
            "source": "upload",
            "size_mb": round(written / (1024 * 1024), 1),
            **asdict(info),
        }

    def save_upload(self, filename: str, stream_chunks) -> dict[str, Any]:
        """Save an uploaded video file under outputs/uploads/ and probe its metadata."""
        target, tmp, handle = self._open_upload_target(filename)

        written = 0
        moved = False
        try:
            with handle:
                for chunk in stream_chunks:
                    if not chunk:
                        continue
                    written += len(chunk)
                    if written > MAX_UPLOAD_BYTES:
                        raise UploadTooLargeError("File exceeds maximum upload limit of 1 GiB.")
                    handle.write(chunk)
            if written == 0:
                raise ValueError("Uploaded file is empty.")
            tmp.replace(target)
            moved = True
            return self._probe_uploaded_file(target, written)
        except BaseException:
            for p in ((tmp, target) if moved else (tmp,)):
                if p.exists():
                    try:
                        p.unlink()
                    except OSError:
                        pass
            raise

    async def save_upload_stream(self, filename: str, async_chunks) -> dict[str, Any]:
        """Validate filename first, then stream async chunks directly to disk with size checks."""
        target, tmp, handle = self._open_upload_target(filename)

        written = 0
        moved = False
        try:
            with handle:
                async for chunk in async_chunks:
                    if not chunk:
                        continue
                    written += len(chunk)
                    if written > MAX_UPLOAD_BYTES:
                        raise UploadTooLargeError("File exceeds maximum upload limit of 1 GiB.")
                    handle.write(chunk)
            if written == 0:
                raise ValueError("Uploaded file is empty.")
            tmp.replace(target)
            moved = True
            return self._probe_uploaded_file(target, written)
        except BaseException:
            for p in ((tmp, target) if moved else (tmp,)):
                if p.exists():
                    try:
                        p.unlink()
                    except OSError:
                        pass
            raise

    def list_jobs(self) -> list[dict[str, Any]]:
        with self._lock:
            return sorted(
                (dict(j) for j in self._jobs.values()),
                key=lambda x: str(x.get("created_at") or ""),
                reverse=True,
            )[:30]

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            job = self._jobs.get(job_id)
            return dict(job) if job else None

    def is_busy(self) -> bool:
        with self._lock:
            return self._active_job_id is not None

    def start_job(
        self,
        *,
        video_key: str,
        polygon: list[list[float]],
        start_sec: float = 0.0,
        duration_sec: float | None = None,
        target_fps: float | None = None,
        output_width: int = 960,
        conf: float = 0.25,
        device: str = "auto",
        show_outside: bool = True,
    ) -> dict[str, Any]:
        video_path = self.resolve_video_path(video_key)
        clean_poly = validate_polygon(polygon)

        clean_start = _validate_finite_float("start_sec", start_sec)
        if clean_start < 0.0:
            raise ValueError("start_sec must be non-negative.")

        clean_duration: float | None = None
        if duration_sec is not None:
            clean_duration = _validate_finite_float("duration_sec", duration_sec)
            if not 0.0 < clean_duration <= 7200.0:
                raise ValueError("duration_sec must be greater than 0 and at most 7200.")

        clean_fps: float | None = None
        if target_fps is not None:
            clean_fps = _validate_finite_float("target_fps", target_fps)
            if not 0.0 < clean_fps <= 60.0:
                raise ValueError("target_fps must be greater than 0 and at most 60.")

        if isinstance(output_width, bool) or not isinstance(output_width, int):
            raise ValueError("Output width must be an even integer between 320 and 1920.")
        if not 320 <= output_width <= 1920 or output_width % 2 != 0:
            raise ValueError("Output width must be an even integer between 320 and 1920.")

        clean_conf = _validate_finite_float("conf", conf)
        if not 0.0 < clean_conf < 1.0:
            raise ValueError("conf must be strictly between 0 and 1.")

        if not isinstance(device, str) or device not in VALID_DEVICES:
            raise ValueError("device must be one of: auto, cuda, cpu.")

        with self._lock:
            if self._active_job_id is not None:
                raise RuntimeError("Another video is currently processing. Please wait or cancel the active job.")

            job_id = f"job-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
            job_dir = self.jobs_dir / job_id
            job_dir.mkdir(parents=True, exist_ok=True)

            job: dict[str, Any] = {
                "job_id": job_id,
                "status": "running",
                "created_at": datetime.now(timezone.utc).isoformat(),
                "video_key": video_key,
                "video_name": video_path.name,
                "roi_polygon": [[round(x, 5), round(y, 5)] for x, y in clean_poly],
                "params": {
                    "start_sec": clean_start,
                    "duration_sec": clean_duration,
                    "target_fps": clean_fps,
                    "output_width": output_width,
                    "conf": clean_conf,
                    "device": device,
                    "show_outside": bool(show_outside),
                },
                "processed_frames": 0,
                "estimated_frames": 1,
                "percent": 0.0,
                "live": None,
                "summary": None,
                "error": None,
                "has_video": False,
            }
            try:
                self._jobs[job_id] = job
                self._active_job_id = job_id
                cancel_event = threading.Event()
                self._cancel_event = cancel_event
                self._persist_job(job)

                thread = threading.Thread(
                    target=self._run_worker,
                    args=(job_id, video_path, clean_poly, job_dir, cancel_event),
                    daemon=True,
                    name=f"traffic-worker-{job_id}",
                )
                self._worker = thread
                thread.start()
            except Exception:
                self._jobs.pop(job_id, None)
                if self._active_job_id == job_id:
                    self._active_job_id = None
                    self._cancel_event = None
                    self._worker = None
                raise
            return dict(job)

    def _run_worker(
        self,
        job_id: str,
        video_path: Path,
        polygon: list[tuple[float, float]],
        job_dir: Path,
        cancel_event: threading.Event,
    ) -> None:
        output_mp4 = job_dir / "output.mp4"
        summary_json = job_dir / "summary.json"
        last_update = 0.0

        def on_progress(done: int, total: int, metrics: FrameMetrics) -> None:
            nonlocal last_update
            now = time.monotonic()
            if done > 1 and (now - last_update) < 0.25 and done < total:
                return
            last_update = now
            with self._lock:
                job = self._jobs[job_id]
                job["processed_frames"] = done
                job["estimated_frames"] = max(done, total)
                job["percent"] = round(min(99.5, 100.0 * done / max(1, total)), 1)
                job["live"] = {
                    "timestamp_sec": round(metrics.timestamp_sec, 2),
                    "occupancy_pct": round(metrics.occupancy * 100.0, 1),
                    "in_roi_total": metrics.in_roi_total,
                    "in_roi_counts": metrics.in_roi_counts,
                    "unique_total": metrics.unique_total,
                    "unique_counts": metrics.unique_counts,
                }

        try:
            params = self._jobs[job_id]["params"]
            report = process_video(
                video_path=video_path,
                polygon=polygon,
                output_mp4=output_mp4,
                summary_json=summary_json,
                device=params["device"],
                conf=params["conf"],
                start_sec=params["start_sec"],
                duration_sec=params["duration_sec"],
                target_fps=params["target_fps"],
                output_width=params["output_width"],
                show_outside=params["show_outside"],
                progress_cb=on_progress,
                cancel_event=cancel_event,
            )
            with self._lock:
                job = self._jobs[job_id]
                job["status"] = "complete"
                job["percent"] = 100.0
                job["processed_frames"] = report["frames_processed"]
                job["estimated_frames"] = report["frames_processed"]
                job["summary"] = report
                job["has_video"] = output_mp4.is_file()
                self._safe_persist_job(job)
        except CancelledError as exc:
            with self._lock:
                job = self._jobs[job_id]
                job["status"] = "cancelled"
                job["error"] = str(exc)
                self._safe_persist_job(job)
        except Exception as exc:
            with self._lock:
                job = self._jobs[job_id]
                job["status"] = "failed"
                job["error"] = str(exc)
                self._safe_persist_job(job)
        finally:
            with self._lock:
                if self._active_job_id == job_id:
                    self._active_job_id = None
                    self._cancel_event = None

    def cancel_job(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                raise FileNotFoundError("Job not found.")
            if self._active_job_id == job_id and self._cancel_event is not None:
                self._cancel_event.set()
            return dict(job)

    def _resolve_job_artifact(self, job_id: str, filename: str, missing_msg: str) -> Path:
        if not _is_valid_entry_name(job_id):
            raise ValueError("Invalid job ID.")
        jobs_root = self.jobs_dir.resolve()
        job_dir = (jobs_root / job_id).resolve()
        if job_dir.parent != jobs_root or job_dir.name != job_id:
            raise ValueError("Invalid job ID.")
        path = (job_dir / filename).resolve()
        if path.parent != job_dir or not path.is_file():
            raise FileNotFoundError(missing_msg)
        return path

    def job_video_path(self, job_id: str) -> Path:
        return self._resolve_job_artifact(
            job_id,
            "output.mp4",
            "Output video is not ready or does not exist.",
        )

    def job_summary_path(self, job_id: str) -> Path:
        return self._resolve_job_artifact(
            job_id,
            "summary.json",
            "JSON summary report does not exist.",
        )
