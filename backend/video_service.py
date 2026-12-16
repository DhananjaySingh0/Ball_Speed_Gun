"""
Video Processing Service for Input Video Mode.
Handles video upload, metadata extraction and the background radar gun analysis.
"""

from typing import Dict, Optional, Any
import os
import sys
import json
import uuid
import threading
import hashlib
import logging
import cv2
import numpy as np

try:
    from .storage_paths import (GUEST_PLAYER_ID, TASKS_DIR, WEBSITE_INPUT_DIR, WEBSITE_OUTPUT_DIR,
                                ball_folder, reserve_ball_file)
except ImportError:
    from storage_paths import (GUEST_PLAYER_ID, TASKS_DIR, WEBSITE_INPUT_DIR, WEBSITE_OUTPUT_DIR,
                               ball_folder, reserve_ball_file)

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(CURRENT_DIR)
if CURRENT_DIR not in sys.path:
    sys.path.insert(0, CURRENT_DIR)
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import v5_adapter

logger = logging.getLogger("ZootaDRS.VideoService")


class VideoService:
    """Manages video storage, metadata and background analysis."""

    def __init__(self, upload_dir: str = WEBSITE_INPUT_DIR,
                 output_dir: str = WEBSITE_OUTPUT_DIR):
        self.upload_dir = upload_dir
        os.makedirs(self.upload_dir, exist_ok=True)
        self.output_dir = output_dir
        os.makedirs(self.output_dir, exist_ok=True)
        self.task_dir = TASKS_DIR
        os.makedirs(self.task_dir, exist_ok=True)
        self._video_cache: Dict[str, cv2.VideoCapture] = {}

        # Background analysis tasks: task_id -> task status & results
        self.tasks: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.Lock()
        self._disk_lock = threading.Lock()

    def _save_task_to_disk(self, task_id: str, data: Dict[str, Any]):
        """Persists task state to disk for cross-worker process availability."""
        import time
        try:
            path = os.path.join(self.task_dir, f"{task_id}.json")
            temp_path = f"{path}.tmp"
            with self._disk_lock:
                with open(temp_path, "w", encoding="utf-8") as f:
                    json.dump(data, f, default=str)
                for attempt in range(5):
                    try:
                        os.replace(temp_path, path)
                        return
                    except PermissionError:
                        if attempt == 4:
                            raise
                        time.sleep(0.02)
        except Exception as e:
            logger.debug(f"Task {task_id} persistence to disk notice: {e}")

    def _load_task_from_disk(self, task_id: str) -> Optional[Dict[str, Any]]:
        """Loads task state from disk if not present in memory."""
        path = os.path.join(self.task_dir, f"{task_id}.json")
        with self._disk_lock:
            if os.path.isfile(path):
                try:
                    with open(path, "r", encoding="utf-8") as f:
                        return json.load(f)
                except Exception as e:
                    logger.debug(f"Task {task_id} disk read notice: {e}")
        return None

    def _reserve_input(self, filename: Optional[str], player_id: Optional[str]) -> str:
        """Path of the player's next ball<N> input file, keeping the original extension."""
        pid = player_id or GUEST_PLAYER_ID
        ext = os.path.splitext(os.path.basename(filename or ""))[1] or ".mp4"
        _, path = reserve_ball_file(os.path.join(self.upload_dir, pid), os.path.join(self.output_dir, pid), pid, ext)
        return path

    def save_uploaded_file_stream(self, upload_file, player_id: Optional[str] = None) -> Dict[str, Any]:
        """Streams uploaded video in chunks directly to disk to minimize memory footprint."""
        dest_path = self._reserve_input(getattr(upload_file, "filename", None), player_id)

        with open(dest_path, "wb") as f:
            while chunk := upload_file.file.read(1024 * 1024):
                f.write(chunk)

        try:
            metadata = self.get_video_metadata(dest_path)
        except (ValueError, FileNotFoundError):
            try:
                os.remove(dest_path)          # an unreadable file is not a delivery: it must not take a ball number
            except OSError:
                pass
            raise
        return {
            "file_name": os.path.basename(dest_path),
            "file_path": dest_path,
            "metadata": metadata
        }

    def get_video_metadata(self, video_path: str) -> Dict[str, Any]:
        """Extracts complete metadata using OpenCV and hashlib."""
        if not os.path.isfile(video_path):
            raise FileNotFoundError(f"Video file not found: {video_path}")

        cap = cv2.VideoCapture(video_path)
        if not cap.isOpened():
            raise ValueError(f"Could not open video file: {video_path}")

        w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        fps = float(cap.get(cv2.CAP_PROP_FPS))
        # the frame rate the file itself declares; None when it declares none (fps below then falls back to 30)
        fps_reported = round(fps, 2) if (fps > 0 and np.isfinite(fps)) else None
        if fps <= 0 or np.isnan(fps):
            fps = 30.0
        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        duration = float(total_frames / fps) if fps > 0 else 0.0

        # Compute SHA256
        sha = hashlib.sha256()
        with open(video_path, "rb") as f:
            while chunk := f.read(65536):
                sha.update(chunk)
        file_hash = sha.hexdigest()
        cap.release()

        return {
            "file_name": os.path.basename(video_path),
            "file_path": video_path,
            "file_hash": file_hash,
            "width": w,
            "height": h,
            "fps": round(fps, 2),
            "fps_reported": fps_reported,
            "total_frames": total_frames,
            "duration_seconds": round(duration, 2)
        }


    def start_video_analysis(
        self,
        video_path: str,
        custom_calibration: Optional[Dict[str, Any]] = None,
        radar_speed: Optional[float] = None,
        player_id: Optional[str] = None,
    ) -> str:
        """
        Launches full V5 video delivery analysis in a background thread.
        Returns a unique task_id for tracking progress.
        """
        task_id = str(uuid.uuid4())
        initial_state = {
            "task_id": task_id,
            "video_path": video_path,
            "player_id": player_id,
            "status": "processing",
            "progress_pct": 0.0,
            "stage": "Initializing V5 bowling analysis engine...",
            "result": None,
            "error": None
        }
        with self._lock:
            self.tasks[task_id] = initial_state
        self._save_task_to_disk(task_id, initial_state)

        artifact_names = {
            "v5_report": "v5_report.json",
            "ball_tracking_debug": "ball_track_debug.png",
            "kalman_2d_debug": "ball_2d_kalman_debug.png",
            "kalman_3d_debug": "ball_3d_kalman_debug.png",
            "line_calibration_debug": "line_calibration_debug.png",
            "homography_debug": "homography_debug.png",
            "release_debug": "release_debug.png",
            "radar_frame": "radar_frame.jpg",
        }

        def _url_builder(kind: str, _path: str) -> Optional[str]:
            if kind == "input_video":
                return f"/api/video/input/{task_id}"
            if kind == "annotated_video":
                return f"/api/video/download/final/{task_id}"
            if kind == "json_report":
                return f"/api/video/download/json/{task_id}"
            if kind == "excel_report":
                return f"/api/video/download/excel/{task_id}"
            if kind in artifact_names:
                return f"/api/video/artifact/{task_id}/{artifact_names[kind]}"
            return None

        def worker():
            try:
                def on_progress(pct: float, stage: str):
                    with self._lock:
                        if task_id in self.tasks:
                            self.tasks[task_id]["progress_pct"] = round(pct, 1)
                            self.tasks[task_id]["stage"] = stage
                            self._save_task_to_disk(task_id, self.tasks[task_id])

                def on_speed(early: Dict[str, Any]):
                    with self._lock:
                        if task_id in self.tasks:
                            self.tasks[task_id]["early_result"] = early
                            self._save_task_to_disk(task_id, self.tasks[task_id])

                output_dir = self._result_dir(video_path, player_id, task_id)
                res = v5_adapter.run_v5_pipeline(
                    video_path=video_path,
                    output_dir=output_dir,
                    player_id=player_id,
                    job_id=task_id,
                    radar_speed=radar_speed,
                    generate_videos=True,
                    generate_excel=True,
                    url_builder=_url_builder,
                    progress_callback=on_progress,
                    speed_callback=on_speed,
                )

                with self._lock:
                    if task_id in self.tasks:
                        self.tasks[task_id]["status"] = "completed"
                        self.tasks[task_id]["progress_pct"] = 100.0
                        self.tasks[task_id]["stage"] = "Analysis finished successfully."
                        self.tasks[task_id]["result"] = res
                        self._save_task_to_disk(task_id, self.tasks[task_id])

            except Exception as e:
                logger.error(f"Error in video analysis worker: {e}", exc_info=True)
                with self._lock:
                    if task_id in self.tasks:
                        self.tasks[task_id]["status"] = "failed"
                        self.tasks[task_id]["stage"] = f"Analysis error: {str(e)}"
                        self.tasks[task_id]["error"] = str(e)
                        self._save_task_to_disk(task_id, self.tasks[task_id])

        thread = threading.Thread(target=worker, daemon=True)
        thread.start()
        return task_id

    def _result_dir(self, video_path: str, player_id: Optional[str], task_id: str) -> str:
        """<output_dir>/<player>/ball<N> for that player's uploaded ball, else .../<task_id>.

        A ball<N>_ file that is not in the player's own input folder (a quick-test sample, say) must
        not write over the results of the player's ball N.
        """
        pid = player_id or GUEST_PLAYER_ID
        own_folder = os.path.join(self.upload_dir, pid)
        uploaded = os.path.normcase(os.path.realpath(os.path.dirname(video_path))) == \
            os.path.normcase(os.path.realpath(own_folder))
        return os.path.join(self.output_dir, pid, (uploaded and ball_folder(video_path)) or task_id)

    def get_task_record(self, task_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            task = self.tasks.get(task_id)
        if not task:
            task = self._load_task_from_disk(task_id)
        return task

    def get_task_status(self, task_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            task = self.tasks.get(task_id)
        if not task:
            task = self._load_task_from_disk(task_id)
        if not task:
            return None
        return {
            "task_id": task["task_id"],
            "status": task["status"],
            "progress_pct": task["progress_pct"],
            "stage": task["stage"],
            "early_result": task.get("early_result"),   # the speed, while the video is still being made
            "error": task.get("error")
        }

    def get_task_result(self, task_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            task = self.tasks.get(task_id)
        if not task:
            task = self._load_task_from_disk(task_id)
        if not task:
            return None
        return task.get("result")