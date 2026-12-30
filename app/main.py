"""FastAPI application for ROI vehicle density measurement and video embedding."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from app.jobs import JobManager, UploadTooLargeError
from app.security import harden, require_trusted_origin
from core.pipeline import extract_frame_jpeg
from core.tracker import resolve_weights_path

REPO_ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = REPO_ROOT / "static"


def _sanitize_json_value(value: Any) -> Any:
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, (str, int, bool)) or value is None:
        return value
    if isinstance(value, dict):
        return {str(k): _sanitize_json_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_sanitize_json_value(v) for v in value]
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


def _public_error_detail(exc: Exception, fallback: str) -> str:
    msg = str(exc).strip()
    if not msg or "\\" in msg or ":/" in msg:
        return fallback
    return msg


class StartJobRequest(BaseModel):
    video_key: str = Field(..., min_length=3, max_length=200)
    polygon: list[list[float]] = Field(..., min_length=3, max_length=64)
    start_sec: float = Field(default=0.0, ge=0.0, allow_inf_nan=False)
    duration_sec: float | None = Field(default=None, gt=0.0, le=7200.0, allow_inf_nan=False)
    target_fps: float | None = Field(default=None, gt=0.0, le=60.0, allow_inf_nan=False)
    output_width: int = Field(default=960, ge=320, le=1920)
    conf: float = Field(default=0.25, ge=0.05, le=0.95, allow_inf_nan=False)
    device: Literal["auto", "cuda", "cpu"] = "auto"
    show_outside: bool = True

    @field_validator("start_sec", "duration_sec", "target_fps", "output_width", "conf", mode="before")
    @classmethod
    def _reject_bool(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("Boolean value is not allowed for numeric fields.")
        return value

    @field_validator("output_width")
    @classmethod
    def _require_even_width(cls, value: int) -> int:
        if value % 2 != 0:
            raise ValueError("Output width must be an even integer.")
        return value


def create_app(
    outputs_dir: Path | str | None = None,
    demo_dir: Path | str | None = None,
    trusted_origins: tuple[str, ...] | None = None,
) -> FastAPI:
    app = FastAPI(title="CCTV Traffic Density & Vehicle Counter", version="1.0.0")
    harden(app, origins=trusted_origins)

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(_request: Request, exc: RequestValidationError):
        return JSONResponse(status_code=422, content={"detail": _sanitize_json_value(exc.errors())})

    manager = JobManager(outputs_dir=outputs_dir, demo_dir=demo_dir)
    app.state.manager = manager

    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/api/health")
    def health():
        cuda_ok = False
        gpu_name = None
        try:
            import torch

            cuda_ok = torch.cuda.is_available()
            if cuda_ok:
                gpu_name = torch.cuda.get_device_name(0)
        except Exception:
            pass

        weights = resolve_weights_path()
        weights_found = Path(weights).is_file()
        return {
            "status": "ok",
            "cuda_available": cuda_ok,
            "gpu_name": gpu_name,
            "weights_path": str(weights),
            "weights_ready": weights_found,
            "busy": manager.is_busy(),
        }

    @app.get("/api/videos")
    def list_videos():
        return {"videos": manager.list_videos()}

    @app.post("/api/videos/upload", dependencies=[Depends(require_trusted_origin)])
    async def upload_video(request: Request, filename: str = Query(..., min_length=3, max_length=160)):
        try:
            item = await manager.save_upload_stream(filename, request.stream())
        except UploadTooLargeError as exc:
            raise HTTPException(status_code=413, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            detail = _public_error_detail(exc, "Unable to read video file.")
            if detail != "Unable to read video file.":
                detail = f"Unable to read video file: {detail}"
            raise HTTPException(status_code=400, detail=detail) from exc
        return item

    @app.get("/api/videos/{source}/{name}/frame")
    def get_video_frame(source: str, name: str, second: float = Query(default=0.0, ge=0.0, allow_inf_nan=False)):
        try:
            path = manager.resolve_video_path(f"{source}/{name}")
            jpeg = extract_frame_jpeg(path, second=second)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(
                status_code=400,
                detail=_public_error_detail(exc, "Unable to extract video frame."),
            ) from exc
        return Response(content=jpeg, media_type="image/jpeg")

    @app.get("/api/jobs")
    def list_jobs():
        return {"busy": manager.is_busy(), "jobs": manager.list_jobs()}

    @app.post("/api/jobs", dependencies=[Depends(require_trusted_origin)])
    def start_job(payload: StartJobRequest):
        try:
            return manager.start_job(**payload.model_dump())
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.get("/api/jobs/{job_id}")
    def get_job(job_id: str):
        job = manager.get_job(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Job not found.")
        return job

    @app.post("/api/jobs/{job_id}/cancel", dependencies=[Depends(require_trusted_origin)])
    def cancel_job(job_id: str):
        try:
            return manager.cancel_job(job_id)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/jobs/{job_id}/video")
    def stream_job_video(job_id: str):
        try:
            path = manager.job_video_path(job_id)
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return FileResponse(path, media_type="video/mp4")

    @app.get("/api/jobs/{job_id}/download")
    def download_job_video(job_id: str):
        try:
            path = manager.job_video_path(job_id)
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        job = manager.get_job(job_id) or {}
        raw_name = str(job.get("video_name") or "").strip()
        stem = Path(raw_name).stem.strip() if raw_name else ""
        if not stem:
            stem = job_id
        return FileResponse(
            path,
            media_type="video/mp4",
            filename=f"{stem}_traffic_embedded.mp4",
        )

    @app.get("/api/jobs/{job_id}/summary")
    def download_job_summary(job_id: str):
        try:
            path = manager.job_summary_path(job_id)
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return FileResponse(
            path,
            media_type="application/json",
            filename=f"{job_id}_summary.json",
        )

    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
    return app


app = create_app()
