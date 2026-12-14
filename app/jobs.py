"""Single-worker background job manager and read-only Demo_Data / upload catalog."""

from __future__ import annotations

import json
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
MAX_UPLOAD_BYTES = 1024 * 1024 * 1024  # 1 GiB
SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


def sanitize_filename(name: str) -> str:
    base = Path(name).name.strip()
    cleaned = SAFE_NAME_RE.sub("_", base).strip("._")
    if not cleaned:
        raise ValueError("Tên file video không hợp lệ.")
    ext = Path(cleaned).suffix.lower()
    if ext not in ALLOWED_VIDEO_EXTS:
        raise ValueError(
            f"Định dạng '{ext or 'trống'}' không được hỗ trợ. Dùng: {', '.join(sorted(ALLOWED_VIDEO_EXTS))}."
        )
    return cleaned[:120]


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
                data = json.loads(meta_file.read_text(encoding="utf-8"))
                job_id = str(data.get("job_id") or meta_file.parent.name)
                if data.get("status") in {"queued", "running"}:
                    data["status"] = "interrupted"
                    data["error"] = "Server đã khởi động lại khi tác vụ chưa hoàn tất."
                self._jobs[job_id] = data
            except Exception:
                continue

    def _persist_job(self, job: dict[str, Any]) -> None:
        job_folder = self.jobs_dir / job["job_id"]
        job_folder.mkdir(parents=True, exist_ok=True)
        tmp = job_folder / "job.json.tmp"
        tmp.write_text(json.dumps(job, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(job_folder / "job.json")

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
                if path.is_file() and path.suffix.lower() in ALLOWED_VIDEO_EXTS:
                    info = self._cached_probe(path)
                    if info is None:
                        continue
                    items.append(
                        {
                            "video_key": f"demo/{path.name}",
                            "name": path.name,
                            "source": "demo",
                            "size_mb": round(path.stat().st_size / (1024 * 1024), 1),
                            **asdict(info),
                        }
                    )

        if self.uploads_dir.is_dir():
            for path in sorted(
                self.uploads_dir.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True
            ):
                if path.is_file() and path.suffix.lower() in ALLOWED_VIDEO_EXTS:
                    info = self._cached_probe(path)
                    if info is None:
                        continue
                    items.append(
                        {
                            "video_key": f"upload/{path.name}",
                            "name": path.name,
                            "source": "upload",
                            "size_mb": round(path.stat().st_size / (1024 * 1024), 1),
                            **asdict(info),
                        }
                    )
        return items

    def resolve_video_path(self, video_key: str) -> Path:
        """Resolve a 'demo/<name>' or 'upload/<name>' key safely without path traversal."""
        if "/" not in video_key:
            raise FileNotFoundError("Khóa video không hợp lệ.")
        prefix, name = video_key.split("/", 1)
        if Path(name).name != name or name in {".", ".."}:
            raise ValueError("Tên file không hợp lệ.")

        if prefix == "demo":
            root = self.demo_dir
        elif prefix == "upload":
            root = self.uploads_dir
        else:
            raise ValueError("Nguồn video không hợp lệ.")

        target = (root / name).resolve()
        if target.parent != root.resolve() or not target.is_file():
            raise FileNotFoundError(f"Không tìm thấy video: {video_key}")
        return target

    def save_upload(self, filename: str, stream_chunks) -> dict[str, Any]:
        """Save an uploaded video file under outputs/uploads/ and probe its metadata."""
        cleaned = sanitize_filename(filename)
        stem = Path(cleaned).stem
        ext = Path(cleaned).suffix.lower()
        unique_name = f"{stem}_{uuid.uuid4().hex[:6]}{ext}"
        target = (self.uploads_dir / unique_name).resolve()
        tmp = target.with_suffix(ext + ".part")

        written = 0
        try:
            with tmp.open("wb") as handle:
                for chunk in stream_chunks:
                    written += len(chunk)
                    if written > MAX_UPLOAD_BYTES:
                        raise ValueError("File vượt quá giới hạn tối đa 1 GiB.")
                    handle.write(chunk)
            if written == 0:
                raise ValueError("File upload rỗng.")
            tmp.replace(target)
            info = probe_video(target)
        except Exception:
            for p in (tmp, target):
                if p.exists():
                    try:
                        p.unlink()
                    except OSError:
                        pass
            raise

        self._probe_cache[str(target)] = (
            target.stat().st_mtime,
            target.stat().st_size,
            info,
        )
        return {
            "video_key": f"upload/{target.name}",
            "name": target.name,
            "source": "upload",
            "size_mb": round(written / (1024 * 1024), 1),
            **asdict(info),
        }

    def list_jobs(self) -> list[dict[str, Any]]:
        with self._lock:
            return sorted(
                (dict(j) for j in self._jobs.values()),
                key=lambda x: x.get("created_at", ""),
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
        if not 320 <= int(output_width) <= 1920 or int(output_width) % 2 != 0:
            raise ValueError("Chiều rộng output phải là số chẵn trong khoảng 320..1920.")

        with self._lock:
            if self._active_job_id is not None:
                raise RuntimeError("Đang có một video khác đang xử lý. Vui lòng chờ hoặc hủy tác vụ hiện tại.")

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
                    "start_sec": float(start_sec),
                    "duration_sec": float(duration_sec) if duration_sec else None,
                    "target_fps": float(target_fps) if target_fps else None,
                    "output_width": int(output_width),
                    "conf": float(conf),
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
                self._persist_job(job)
        except CancelledError as exc:
            with self._lock:
                job = self._jobs[job_id]
                job["status"] = "cancelled"
                job["error"] = str(exc)
                self._persist_job(job)
        except Exception as exc:
            with self._lock:
                job = self._jobs[job_id]
                job["status"] = "failed"
                job["error"] = str(exc)
                self._persist_job(job)
        finally:
            with self._lock:
                if self._active_job_id == job_id:
                    self._active_job_id = None
                    self._cancel_event = None

    def cancel_job(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                raise FileNotFoundError("Không tìm thấy tác vụ.")
            if self._active_job_id == job_id and self._cancel_event is not None:
                self._cancel_event.set()
            return dict(job)

    def job_video_path(self, job_id: str) -> Path:
        if Path(job_id).name != job_id:
            raise ValueError("ID tác vụ không hợp lệ.")
        path = (self.jobs_dir / job_id / "output.mp4").resolve()
        if not path.is_file():
            raise FileNotFoundError("Video output chưa sẵn sàng hoặc không tồn tại.")
        return path

    def job_summary_path(self, job_id: str) -> Path:
        if Path(job_id).name != job_id:
            raise ValueError("ID tác vụ không hợp lệ.")
        path = (self.jobs_dir / job_id / "summary.json").resolve()
        if not path.is_file():
            raise FileNotFoundError("File báo cáo JSON chưa tồn tại.")
        return path
