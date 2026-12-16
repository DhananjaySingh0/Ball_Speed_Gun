"""
FastAPI Server for Zoota-Style Cricket Vision DRS & Calibration Platform.
Provides high-performance REST APIs and real-time WebSockets for Live Camera and Input Video Modes.
"""

from typing import Dict, List, Optional, Any
import os
import sys
import json
import logging
import cv2
from fastapi import FastAPI, UploadFile, File, Form, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(CURRENT_DIR)
if CURRENT_DIR not in sys.path:
    sys.path.insert(0, CURRENT_DIR)
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

try:
    from .video_service import VideoService
    from .storage_paths import (LEGACY_RESULTS_DIR, LEGACY_UPLOADS_DIR, WEBSITE_INPUT_DIR,
                                WEBSITE_OUTPUT_DIR, website_player_id)
except ImportError:
    from video_service import VideoService
    from storage_paths import (LEGACY_RESULTS_DIR, LEGACY_UPLOADS_DIR, WEBSITE_INPUT_DIR,
                               WEBSITE_OUTPUT_DIR, website_player_id)

logging.basicConfig(level=logging.INFO, format="[%(asctime)s] [%(levelname)s] [%(name)s]: %(message)s")
logger = logging.getLogger("ZootaDRS.Server")

# Create FastAPI app
app = FastAPI(
    title="Zoota Cricket Vision & DRS Calibration Platform",
    description="Professional Cricket Stump Detection, 20.12m DRS Line, Ball Tracking & Bowling Speed Analysis",
    version="2.0.0"
)

# CORS configuration: configurable via CORS_ORIGINS environment variable
cors_env = os.getenv("CORS_ORIGINS", "*")
allowed_origins = [o.strip() for o in cors_env.split(",") if o.strip()] or ["*"]

app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins if allowed_origins != ["*"] else ["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Mobile app API (/api/app/...): player_id uploads with automatic analysis
try:
    from .app_api import router as app_api_router, start_worker as start_app_worker
except ImportError:
    from app_api import router as app_api_router, start_worker as start_app_worker

app.include_router(app_api_router)

try:
    from .app_admin import router as app_admin_router
except ImportError:
    from app_admin import router as app_admin_router

app.include_router(app_admin_router)
start_app_worker()


@app.middleware("http")
async def video_paths_only(request, call_next):
    """`video_path` query parameters may only point at video files (not .env, /proc, etc.)."""
    video_path = request.query_params.get("video_path")
    if video_path and not os.path.realpath(video_path).lower().endswith((".mp4", ".mov", ".avi", ".webm")):
        return JSONResponse(status_code=400, content={"detail": "video_path must be a video file."})
    return await call_next(request)


@app.get("/health")
@app.get("/api/health")
def health_check():
    """Liveness/readiness probe for Docker, Kubernetes, and DigitalOcean."""
    return {
        "status": "healthy",
        "service": "cricket-ball-speed",
        "version": "2.0.0"
    }

# Initialize engines and services
video_service = VideoService(upload_dir=WEBSITE_INPUT_DIR, output_dir=WEBSITE_OUTPUT_DIR)


def _website_input_dirs() -> List[str]:
    """The website input folder and its player sub-folders."""
    root = video_service.upload_dir
    if not os.path.isdir(root):
        return [root]
    return [root] + sorted(entry.path for entry in os.scandir(root) if entry.is_dir())


def _find_video(video_path: str) -> str:
    """Resolves a relative video path against the project and the video folders."""
    if os.path.isabs(video_path):
        return video_path
    for folder in [ROOT_DIR, *_website_input_dirs(), LEGACY_UPLOADS_DIR, LEGACY_RESULTS_DIR]:
        candidate = os.path.join(folder, video_path)
        if os.path.isfile(candidate):
            return candidate
    return video_path


def _upload_owner(video_path: str) -> Optional[str]:
    """Player ID of the website input folder that holds the video, if it is in one."""
    folder = os.path.dirname(os.path.realpath(video_path))
    root = os.path.realpath(video_service.upload_dir)
    if os.path.normcase(os.path.dirname(folder)) != os.path.normcase(root):
        return None
    return website_player_id(os.path.basename(folder))

# Active calibration cache


# -----------------------------------------------------------------------------
# Pydantic Schemas
# -----------------------------------------------------------------------------


class AnalyzeVideoRequest(BaseModel):
    video_path: str
    radar_speed: Optional[float] = None
    custom_calibration: Optional[Dict[str, Any]] = None
    player_id: Optional[str] = None


# -----------------------------------------------------------------------------
# Live Camera Endpoints
# -----------------------------------------------------------------------------


# -----------------------------------------------------------------------------
# Input Video Endpoints
# -----------------------------------------------------------------------------
@app.get("/api/sample_videos")
def list_sample_videos():
    """Discovers available video files in storage directories for instant one-click testing."""
    sample_files = []
    search_dirs = [
        ROOT_DIR,
        *_website_input_dirs(),
        LEGACY_UPLOADS_DIR
    ]

    seen_paths = set()
    for sdir in search_dirs:
        if os.path.isdir(sdir):
            for fname in os.listdir(sdir):
                if fname.lower().endswith((".mp4", ".mov", ".avi", ".webm")):
                    fpath = os.path.join(sdir, fname)
                    if fpath in seen_paths or not os.path.isfile(fpath):
                        continue
                    seen_paths.add(fpath)
                    try:
                        # Lightweight header probe without full hash to keep fast
                        cap = cv2.VideoCapture(fpath)
                        if cap.isOpened():
                            w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
                            h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
                            fps = float(cap.get(cv2.CAP_PROP_FPS)) or 30.0
                            tot = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
                            cap.release()
                            sample_files.append({
                                "name": fname,
                                "path": fpath,
                                "size_bytes": os.path.getsize(fpath),
                                "metadata": {
                                    "file_name": fname,
                                    "file_path": fpath,
                                    "width": w,
                                    "height": h,
                                    "fps": round(fps, 1),
                                    "total_frames": tot,
                                    "duration_seconds": round(tot / fps, 2) if fps > 0 else 0.0
                                }
                            })
                    except Exception:
                        pass

    return {"sample_videos": sample_files}


_BAD_PLAYER_ID = "Invalid player ID: use letters, numbers, '-' or '_' only (max 64)."


@app.post("/api/video/upload")
def upload_video_file(file: UploadFile = File(...), player_id: Optional[str] = Form(None)):
    """Uploads a cricket video for Input Video Mode analysis."""
    if not file or not file.filename:
        raise HTTPException(status_code=400, detail="Valid video file must be provided.")
    pid = website_player_id(player_id)
    if pid is None:
        raise HTTPException(status_code=400, detail=_BAD_PLAYER_ID)
    try:
        res = video_service.save_uploaded_file_stream(file, pid)
    except (ValueError, FileNotFoundError):              # not a readable video: nothing is kept or analysed
        raise HTTPException(status_code=400, detail="The uploaded file is not a readable video. It may be corrupted "
                                                    "or in an unsupported format.")
    return {**res, "player_id": pid}


@app.get("/api/video/metadata")
def get_video_metadata_endpoint(video_path: str = Query(...)):
    """Retrieves full metadata for a video file."""
    if not os.path.isfile(video_path):
        raise HTTPException(status_code=404, detail="Video file not found.")
    meta = video_service.get_video_metadata(video_path)
    return meta


@app.get("/api/video/stream")
def stream_video(video_path: str = Query(...)):
    """Streams a video file for HTML5 video playback."""
    v_path = _find_video(video_path)

    if not os.path.isfile(v_path):
        raise HTTPException(status_code=404, detail="Video file not found.")

    ext = os.path.splitext(v_path)[1].lower()
    media_type = "video/quicktime" if ext == ".mov" else ("video/webm" if ext == ".webm" else "video/mp4")

    return FileResponse(
        v_path,
        media_type=media_type,
        headers={"Accept-Ranges": "bytes"}
    )


# -----------------------------------------------------------------------------
# End-to-End Delivery Analysis Endpoints
# -----------------------------------------------------------------------------
@app.post("/api/video/analyze")
def start_video_delivery_analysis(req: AnalyzeVideoRequest):
    """
    Launches full delivery speed analysis in background.
    Returns task_id for progress polling.
    """
    v_path = _find_video(req.video_path)
    if not os.path.isfile(v_path):
        raise HTTPException(status_code=404, detail=f"Video file not found at: {req.video_path}")

    # An uploaded video belongs to the player whose folder it is in, so input and output match
    player_id = _upload_owner(v_path) or website_player_id(req.player_id)
    if player_id is None:
        raise HTTPException(status_code=400, detail=_BAD_PLAYER_ID)

    task_id = video_service.start_video_analysis(
        video_path=v_path,
        radar_speed=req.radar_speed,
        player_id=player_id
    )
    return {
        "status": "started",
        "task_id": task_id,
        "message": "Analysis started in background task."
    }


@app.get("/api/video/analysis_status/{task_id}")
def get_analysis_status(task_id: str):
    """Returns current analysis percentage and stage description."""
    status = video_service.get_task_status(task_id)
    if not status:
        raise HTTPException(status_code=404, detail="Task ID not found.")
    return status


@app.get("/api/video/analysis_result/{task_id}")
def get_analysis_result(task_id: str):
    """Returns final speed, release speed, C1-C2 speed, QC audit, and output paths."""
    res = video_service.get_task_result(task_id)
    if not res:
        status = video_service.get_task_status(task_id)
        if status and status["status"] == "processing":
            return {"status": "processing", "progress_pct": status["progress_pct"]}
        elif status and status["status"] == "failed":
            raise HTTPException(status_code=500, detail=status.get("error", "Analysis failed."))
        raise HTTPException(status_code=404, detail="Analysis results not ready or task not found.")
    return res


@app.get("/api/video/download/{artifact_type}/{task_id}")
def download_analysis_artifact(artifact_type: str, task_id: str):
    """
    Downloads analysis outputs:
      - 'final': Final processed video MP4
      - 'diagnostic': Diagnostic video MP4
      - 'json': JSON audit report
      - 'excel': Excel XLSX summary report
    """
    res = video_service.get_task_result(task_id)
    if not res:
        raise HTTPException(status_code=404, detail="Results not ready.")

    key_map = {
        "final": ("final_video", "video/mp4", "final_delivery.mp4"),
        "gun": ("gun_video", "video/mp4", "gun_delivery.mp4"),
        "diagnostic": ("diagnostic_video", "video/mp4", "diagnostic_delivery.mp4"),
        "json": ("json_report", "application/json", "delivery_report.json"),
        "excel": ("excel_report", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "delivery_summary.xlsx")
    }

    if artifact_type not in key_map:
        raise HTTPException(status_code=400, detail=f"Invalid artifact type '{artifact_type}'. Must be one of {list(key_map.keys())}.")

    dict_key, media_type, dl_name = key_map[artifact_type]
    file_path = res.get(dict_key)

    if not file_path or not os.path.isfile(file_path):
        raise HTTPException(status_code=404, detail=f"Artifact file {artifact_type} not found at {file_path}.")

    return FileResponse(
        file_path,
        media_type=media_type,
        filename=os.path.basename(file_path) if artifact_type in ("final", "gun") else dl_name
    )


@app.get("/api/video/input/{task_id}")
def download_task_input_video(task_id: str):
    """Serves the original input video for an analysis task."""
    task = video_service.get_task_record(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task ID not found.")
    v_path = task.get("video_path")
    if not v_path or not os.path.isfile(v_path):
        raise HTTPException(status_code=404, detail="Input video file not found.")
    ext = os.path.splitext(v_path)[1].lower()
    media_type = "video/quicktime" if ext == ".mov" else ("video/webm" if ext == ".webm" else "video/mp4")
    return FileResponse(v_path, media_type=media_type, filename=os.path.basename(v_path))


@app.get("/api/video/artifact/{task_id}/{artifact_name}")
def download_task_debug_artifact(task_id: str, artifact_name: str):
    """Serves V5 debug images and V5 raw JSON report for an analysis task."""
    artifact_map = {
        "v5_report.json": ("v5_report", "application/json"),
        "ball_track_debug.png": ("ball_tracking_debug", "image/png"),
        "ball_2d_kalman_debug.png": ("kalman_2d_debug", "image/png"),
        "ball_3d_kalman_debug.png": ("kalman_3d_debug", "image/png"),
        "line_calibration_debug.png": ("line_calibration_debug", "image/png"),
        "homography_debug.png": ("homography_debug", "image/png"),
        "release_debug.png": ("release_debug", "image/png"),
        "radar_frame.jpg": ("radar_frame", "image/jpeg"),
    }
    if artifact_name not in artifact_map:
        raise HTTPException(status_code=400, detail="Unknown artifact name.")
    res = video_service.get_task_result(task_id)
    if not res:
        raise HTTPException(status_code=404, detail="Results not ready.")
    dict_key, media_type = artifact_map[artifact_name]
    file_path = (res.get("debug_artifacts") or {}).get(dict_key)
    if not file_path or not os.path.isfile(file_path):
        raise HTTPException(status_code=404, detail=f"Artifact {artifact_name} not found.")
    return FileResponse(file_path, media_type=media_type, filename=artifact_name)


# -----------------------------------------------------------------------------
# WebSocket for Live Camera Streaming & Speed Dashboard
# -----------------------------------------------------------------------------
# Close codes the client can act on (the 4000 range is reserved for applications)


# -----------------------------------------------------------------------------
# Static Files & SPA Mounting
# -----------------------------------------------------------------------------
STATIC_DIR = os.path.join(ROOT_DIR, "frontend", "static")
FRONTEND_DIR = os.path.join(ROOT_DIR, "frontend")

if not os.path.exists(STATIC_DIR):
    os.makedirs(STATIC_DIR, exist_ok=True)

app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/")
def serve_index():
    """Serves the main single page application."""
    index_path = os.path.join(FRONTEND_DIR, "index.html")
    if os.path.isfile(index_path):
        return FileResponse(index_path, headers={"Cache-Control": "no-store, no-cache, must-revalidate"})
    return {"message": "Zoota DRS Vision API Online. Frontend initializing."}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("backend.app:app", host="0.0.0.0", port=8000, reload=False)
