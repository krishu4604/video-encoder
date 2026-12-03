"""FastAPI backend for StarMaker Live video preparation, verification, and ADB push."""

from __future__ import annotations

import json
import os
import re
import shutil
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from converter import (
    LAYOUT_MODES,
    convert_video,
    get_tool_paths,
    list_adb_devices,
    push_to_adb_device,
)

BASE_DIR = Path(__file__).resolve().parent
JOBS_DIR = BASE_DIR / "jobs"
STATIC_DIR = BASE_DIR / "static"
JOBS_DIR.mkdir(parents=True, exist_ok=True)
STATIC_DIR.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="StarMaker Live Video Prep", version="1.0.0")
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

_JOBS_LOCK = threading.Lock()
_JOBS: dict[str, dict] = {}
_DEFAULT_WORKERS = "1" if os.environ.get("RAILWAY_ENVIRONMENT") else "2"
_EXECUTOR = ThreadPoolExecutor(max_workers=max(1, int(os.environ.get("CONVERSION_WORKERS", _DEFAULT_WORKERS))))
_JOB_TTL_SECONDS = int(os.environ.get("JOB_TTL_SECONDS", "3600"))
_MAX_STORED_JOBS = int(os.environ.get("MAX_STORED_JOBS", "10"))


def _save_job(job: dict) -> None:
    """Persist job metadata atomically inside its job folder."""
    job_dir = JOBS_DIR / job["id"]
    job_dir.mkdir(parents=True, exist_ok=True)
    meta_path = job_dir / "job.json"
    tmp_path = job_dir / "job.json.tmp"
    tmp_path.write_text(json.dumps(job, indent=2), encoding="utf-8")
    tmp_path.replace(meta_path)


def _load_existing_jobs() -> None:
    """Reload completed or failed jobs from disk on server startup."""
    for meta_path in sorted(JOBS_DIR.glob("*/job.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            job = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if job.get("stage") in ("queued", "analyzing", "encoding", "verifying"):
            job["stage"] = "error"
            job["error"] = "Interrupted by server restart."
            _save_job(job)
        _JOBS[job["id"]] = job


_load_existing_jobs()


def _sanitize_stem(filename: str) -> str:
    """Convert an arbitrary filename into a clean safe basename without extension."""
    stem = Path(filename or "video").stem
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._-")
    return cleaned or "video"


def _prune_old_jobs() -> None:
    """Remove expired or excess completed/failed job directories to keep container disk usage bounded."""
    now = time.time()
    to_remove: list[str] = []
    with _JOBS_LOCK:
        finished = sorted(
            [j for j in _JOBS.values() if j.get("stage") in ("done", "error")],
            key=lambda j: j.get("created_at", 0),
            reverse=True,
        )
        for idx, job in enumerate(finished):
            age = now - float(job.get("created_at", now))
            if idx >= _MAX_STORED_JOBS or age > _JOB_TTL_SECONDS:
                to_remove.append(job["id"])
        for jid in to_remove:
            _JOBS.pop(jid, None)
    for jid in to_remove:
        shutil.rmtree(JOBS_DIR / jid, ignore_errors=True)


def _run_conversion_job(job_id: str) -> None:
    """Execute FFmpeg conversion and verification in a background worker thread."""
    with _JOBS_LOCK:
        job = _JOBS[job_id]
        input_path = Path(job["input_path"])
        output_path = Path(job["output_path"])
        layout_mode = job["layout_mode"]
        auto_crop = job["auto_crop"]
        bitrate_kbps = job["video_bitrate_kbps"]
        blur_sigma = job["blur_sigma"]
        started_at = time.time()
        job["started_at"] = started_at

    def handle_progress(update: dict) -> None:
        with _JOBS_LOCK:
            cur = _JOBS[job_id]
            cur.update(update)
            cur["elapsed_s"] = round(time.time() - started_at, 1)
            _save_job(cur)

    try:
        result = convert_video(
            input_path,
            output_path,
            layout_mode=layout_mode,
            auto_crop=auto_crop,
            video_bitrate_kbps=bitrate_kbps,
            blur_sigma=blur_sigma,
            on_progress=handle_progress,
        )
        with _JOBS_LOCK:
            cur = _JOBS[job_id]
            cur.update(result)
            cur["stage"] = "done"
            cur["progress"] = 100
            cur["elapsed_s"] = round(time.time() - started_at, 1)
            _save_job(cur)
    except Exception as exc:
        with _JOBS_LOCK:
            cur = _JOBS[job_id]
            cur["stage"] = "error"
            cur["error"] = str(exc)
            cur["elapsed_s"] = round(time.time() - started_at, 1)
            _save_job(cur)
    finally:
        # Remove raw uploaded source file once encoded to save container disk space.
        try:
            input_path.unlink(missing_ok=True)
        except OSError:
            pass
        _prune_old_jobs()


@app.get("/")
def index() -> FileResponse:
    """Serve the single-page studio interface."""
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/health")
def health() -> dict:
    """Report resolved local tool binaries and connected ADB count."""
    tools = get_tool_paths()
    adb_ok = bool(tools.get("adb"))
    cloud_mode = bool(os.environ.get("RAILWAY_ENVIRONMENT") or not adb_ok)
    return {
        "ok": True,
        "ffmpeg": bool(tools.get("ffmpeg")),
        "ffprobe": bool(tools.get("ffprobe")),
        "adb": adb_ok,
        "cloud_mode": cloud_mode,
        "adb_devices": list_adb_devices() if adb_ok else [],
    }


@app.get("/api/jobs")
def list_jobs() -> dict:
    """List recent conversion jobs ordered newest first."""
    with _JOBS_LOCK:
        items = sorted(_JOBS.values(), key=lambda j: j.get("created_at", 0), reverse=True)[:20]
    return {"jobs": items}


@app.post("/api/jobs")
async def create_job(
    file: UploadFile = File(...),
    layout_mode: str = Form("blurred_fill"),
    auto_crop: bool = Form(True),
    video_bitrate_kbps: int = Form(1300),
    blur_sigma: int = Form(18),
) -> JSONResponse:
    """Receive an uploaded video, queue conversion, and return the initial job object."""
    if layout_mode not in LAYOUT_MODES:
        raise HTTPException(status_code=400, detail=f"Invalid layout_mode '{layout_mode}'.")

    job_id = uuid.uuid4().hex[:12]
    job_dir = JOBS_DIR / job_id
    job_dir.mkdir(parents=True, exist_ok=True)

    orig_name = file.filename or "video.mp4"
    ext = Path(orig_name).suffix or ".mp4"
    safe_stem = _sanitize_stem(orig_name)
    out_filename = f"{safe_stem}_StarMaker_Ready.mp4"

    input_path = job_dir / f"input{ext}"
    output_path = job_dir / out_filename

    with input_path.open("wb") as out_fh:
        while True:
            chunk = await file.read(1024 * 1024)
            if not chunk:
                break
            out_fh.write(chunk)
    await file.close()

    job = {
        "id": job_id,
        "original_filename": orig_name,
        "output_filename": out_filename,
        "input_path": str(input_path),
        "output_path": str(output_path),
        "layout_mode": layout_mode,
        "auto_crop": bool(auto_crop),
        "video_bitrate_kbps": int(video_bitrate_kbps),
        "blur_sigma": int(blur_sigma),
        "stage": "queued",
        "progress": 0,
        "speed": "",
        "elapsed_s": 0.0,
        "created_at": time.time(),
        "error": None,
        "adb_push": None,
    }
    with _JOBS_LOCK:
        _JOBS[job_id] = job
        _save_job(job)

    _EXECUTOR.submit(_run_conversion_job, job_id)
    return JSONResponse(status_code=202, content={"job": job})


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str) -> dict:
    """Fetch current progress and verification status for a conversion job."""
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    return {"job": job}


@app.delete("/api/jobs/{job_id}")
def delete_job(job_id: str) -> dict:
    """Delete a finished or failed job and clean up its disk directory."""
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job not found.")
        if job.get("stage") in ("queued", "analyzing", "encoding", "verifying"):
            raise HTTPException(status_code=409, detail="Cannot delete an active job.")
        _JOBS.pop(job_id, None)
    shutil.rmtree(JOBS_DIR / job_id, ignore_errors=True)
    return {"deleted": job_id}


def _get_ready_output(job_id: str) -> tuple[dict, Path]:
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    if job.get("stage") != "done":
        raise HTTPException(status_code=409, detail="Converted video is not ready yet.")
    out_path = Path(job["output_path"])
    if not out_path.is_file():
        raise HTTPException(status_code=404, detail="Output file missing on disk.")
    return job, out_path


@app.get("/api/jobs/{job_id}/preview")
def preview_job(job_id: str) -> FileResponse:
    """Stream the converted MP4 for in-browser playback."""
    job, out_path = _get_ready_output(job_id)
    return FileResponse(out_path, media_type="video/mp4", filename=job["output_filename"])


@app.get("/api/jobs/{job_id}/download")
def download_job(job_id: str) -> FileResponse:
    """Download the converted StarMaker-ready MP4 file."""
    job, out_path = _get_ready_output(job_id)
    return FileResponse(
        out_path,
        media_type="video/mp4",
        filename=job["output_filename"],
        headers={"Content-Disposition": f'attachment; filename="{job["output_filename"]}"'},
    )


@app.get("/api/adb/devices")
def adb_devices() -> dict:
    """Return currently connected Android devices ready over ADB."""
    return {"devices": list_adb_devices()}


class PushRequest(BaseModel):
    serial: Optional[str] = None


@app.post("/api/jobs/{job_id}/push")
def push_job(job_id: str, payload: PushRequest = PushRequest()) -> dict:
    """Push a converted MP4 directly into /sdcard/Download on the connected Android phone."""
    job, out_path = _get_ready_output(job_id)
    try:
        push_info = push_to_adb_device(out_path, job["output_filename"], serial=payload.serial)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    with _JOBS_LOCK:
        _JOBS[job_id]["adb_push"] = push_info
        _save_job(_JOBS[job_id])
    return {"push": push_info}


if __name__ == "__main__":
    import uvicorn

    port = int(os.environ.get("PORT", "8765"))
    host = "0.0.0.0" if os.environ.get("PORT") or os.environ.get("RAILWAY_ENVIRONMENT") else "127.0.0.1"
    uvicorn.run("app:app", host=host, port=port, reload=False)
