"""
Delivery analysis: the speed is the number read from the radar gun in the video, exactly as read.

Used by the website (backend/video_service.py), the mobile app API (backend/app_api.py) and the CLI.
The function and field names are those the mobile app already relies on.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Optional

import cv2

# Safe headless defaults before importing matplotlib / ultralytics consumers
os.environ.setdefault("MPLBACKEND", "Agg")
os.environ.setdefault("MPLCONFIGDIR", tempfile.gettempdir())
os.environ.setdefault("YOLO_CONFIG_DIR", tempfile.gettempdir())

ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from final_video import generate_final_video  # noqa: E402
from excel_report import ExcelReportWriter  # noqa: E402

logger = logging.getLogger("CricketBallSpeed.Analysis")

SUPPORTED_VIDEO_EXTENSIONS = (".mp4", ".mov", ".avi", ".webm")
RADAR_FRAME_FILE = "radar_frame.jpg"   # optional: only written when a radar gun is seen
RADAR_DIR = os.path.join(ROOT_DIR, "radar_gun_package")


def _probe_ffprobe_rotation(video_path: str) -> int:
    """Return clockwise degrees (0, 90, 180, 270) required to display video upright."""
    ffprobe_bin = shutil.which("ffprobe")
    if not ffprobe_bin:
        return 0
    try:
        proc = subprocess.run(
            [
                ffprobe_bin,
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_streams",
                "-of",
                "json",
                video_path,
            ],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return 0
        data = json.loads(proc.stdout)
        streams = data.get("streams") or []
        if not streams:
            return 0
        stream = streams[0]
        for sd in stream.get("side_data_list") or []:
            if "rotation" in sd and sd["rotation"] is not None:
                # FFmpeg Display Matrix rotation is CCW degrees (e.g. -90 == 90 deg CW).
                angle = (-int(round(float(sd["rotation"])))) % 360
                if angle in (90, 180, 270):
                    return angle
        tag_rot = (stream.get("tags") or {}).get("rotate")
        if tag_rot is not None:
            angle = int(round(float(tag_rot))) % 360
            if angle in (90, 180, 270):
                return angle
    except Exception:
        return 0
    return 0


def _normalize_video_orientation(
    video_path: str,
    output_dir: str,
    rotation_deg: int,
    fps: float,
    upright_width: int,
    upright_height: int,
) -> str:
    """
    Create a temporary orientation-baked upright video file so the
    video renderer (which use plain cv2.VideoCapture) gets upright frames
    even on OpenCV builds where CAP_PROP_ORIENTATION_AUTO defaults to 0.
    """
    os.makedirs(output_dir, exist_ok=True)
    base_name = os.path.splitext(os.path.basename(video_path))[0]
    normalized_path = os.path.join(output_dir, f".{base_name}_upright_tmp.mp4")

    ffmpeg_bin = shutil.which("ffmpeg")
    if ffmpeg_bin:
        for ts_flag in (["-fps_mode", "passthrough"], ["-vsync", "0"]):
            cmd = [
                ffmpeg_bin,
                "-y",
                "-i",
                video_path,
                "-map",
                "0:v:0",
                "-c:v",
                "libx264",
                "-preset",
                "fast",
                "-crf",
                "12",
                "-pix_fmt",
                "yuv420p",
                *ts_flag,
                "-an",
                normalized_path,
            ]
            try:
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180, check=False)
                if (
                    proc.returncode == 0
                    and os.path.isfile(normalized_path)
                    and os.path.getsize(normalized_path) > 0
                ):
                    chk = cv2.VideoCapture(normalized_path)
                    try:
                        cw = int(chk.get(cv2.CAP_PROP_FRAME_WIDTH))
                        ch = int(chk.get(cv2.CAP_PROP_FRAME_HEIGHT))
                    finally:
                        chk.release()
                    if cw == upright_width and ch == upright_height:
                        logger.info(
                            "Normalized video orientation (%d deg) with ffmpeg to %s",
                            rotation_deg,
                            normalized_path,
                        )
                        return normalized_path
                    logger.warning(
                        "ffmpeg output dimensions %dx%d did not match expected %dx%d; falling back to OpenCV rotation",
                        cw,
                        ch,
                        upright_width,
                        upright_height,
                    )
                    try:
                        os.remove(normalized_path)
                    except OSError:
                        pass
                    break
            except Exception as exc:
                logger.warning("ffmpeg orientation normalization failed (%s): %s", ts_flag[0], exc)

    rotate_map = {
        90: cv2.ROTATE_90_CLOCKWISE,
        180: cv2.ROTATE_180,
        270: cv2.ROTATE_90_COUNTERCLOCKWISE,
    }
    rotate_code = rotate_map.get(rotation_deg)
    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        raise ValueError(f"Could not open video for orientation normalization: {video_path}")
    writer = None
    try:
        auto_prop = getattr(cv2, "CAP_PROP_ORIENTATION_AUTO", 49)
        cap.set(auto_prop, 1.0)
        ok, first = cap.read()
        if not ok or first is None:
            raise ValueError(f"Could not read frames during orientation normalization: {video_path}")
        auto_rotated = (first.shape[1] == upright_width and first.shape[0] == upright_height)

        fourcc = cv2.VideoWriter_fourcc(*"mp4v")
        writer = cv2.VideoWriter(normalized_path, fourcc, fps, (upright_width, upright_height))
        if not writer.isOpened():
            raise RuntimeError(f"Failed to open VideoWriter for orientation normalization: {normalized_path}")

        frame_idx = 0
        frame = first
        while True:
            if not auto_rotated and rotate_code is not None:
                frame = cv2.rotate(frame, rotate_code)
            if frame.shape[1] != upright_width or frame.shape[0] != upright_height:
                frame = cv2.resize(frame, (upright_width, upright_height))
            writer.write(frame)
            frame_idx += 1
            ok, frame = cap.read()
            if not ok or frame is None:
                break
        if frame_idx < 2:
            raise ValueError(f"Orientation normalization produced fewer than 2 frames: {video_path}")
        logger.info(
            "Normalized video orientation (%d deg) with OpenCV fallback to %s",
            rotation_deg,
            normalized_path,
        )
        return normalized_path
    finally:
        cap.release()
        if writer is not None:
            writer.release()


def validate_input_video(video_path: str) -> Dict[str, Any]:
    """Validate that input video exists, has a supported format, and is decodable."""
    if not video_path or not os.path.isfile(video_path):
        raise FileNotFoundError(f"Input video file not found: {video_path}")
    ext = os.path.splitext(video_path)[1].lower()
    if ext not in SUPPORTED_VIDEO_EXTENSIONS:
        raise ValueError(
            f"Unsupported video format '{ext}'. Supported: {', '.join(SUPPORTED_VIDEO_EXTENSIONS)}"
        )
    if os.path.getsize(video_path) <= 0:
        raise ValueError(f"Input video file is empty: {video_path}")

    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        raise ValueError(f"Corrupted or unreadable video file: {video_path}")
    try:
        width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        fps = float(cap.get(cv2.CAP_PROP_FPS))
        fourcc_int = int(cap.get(cv2.CAP_PROP_FOURCC))
        codec = "".join(chr((fourcc_int >> (8 * i)) & 0xFF) for i in range(4)).strip("\x00 ") or None
        auto_prop = getattr(cv2, "CAP_PROP_ORIENTATION_AUTO", 49)
        meta_prop = getattr(cv2, "CAP_PROP_ORIENTATION_META", 48)
        auto_enabled = bool(cap.get(auto_prop))
        rotation_deg = int(round(float(cap.get(meta_prop) or 0.0))) % 360
        ok, first_frame = cap.read()
        if not ok or first_frame is None:
            raise ValueError(f"Could not decode first frame from video: {video_path}")
        if width <= 0 or height <= 0:
            height, width = first_frame.shape[:2]
        if width <= 0 or height <= 0:
            raise ValueError(f"Invalid video dimensions ({width}x{height}) in: {video_path}")
        if not (fps and fps > 0):
            raise ValueError(f"Invalid video FPS ({fps}) in: {video_path}")
        ok2, _ = cap.read()
        if not ok2:
            raise ValueError(f"Video has fewer than 2 decodable frames: {video_path}")
    finally:
        cap.release()

    if rotation_deg not in (90, 180, 270):
        rotation_deg = _probe_ffprobe_rotation(video_path)

    needs_normalization = (not auto_enabled) and (rotation_deg in (90, 180, 270))
    upright_width, upright_height = (
        (height, width) if (needs_normalization and rotation_deg in (90, 270)) else (width, height)
    )

    return {
        "width": upright_width,
        "height": upright_height,
        "fps": fps,
        "codec": codec,
        "rotation_deg": rotation_deg,
        "orientation_auto_applied": auto_enabled,
        "needs_orientation_normalization": needs_normalization,
    }


def _verify_rendered_video(video_path: str) -> Dict[str, Any]:
    """Confirm the rendered output video exists on disk and contains decodable frames."""
    if not video_path or not os.path.isfile(video_path):
        raise RuntimeError(f"Annotated video was not written: {video_path}")
    if os.path.getsize(video_path) <= 0:
        raise RuntimeError(f"Annotated video file is empty: {video_path}")
    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        raise RuntimeError(f"Annotated video could not be opened for verification: {video_path}")
    try:
        ok, frame = cap.read()
        if not ok or frame is None:
            raise RuntimeError(f"Annotated video contains no decodable frames: {video_path}")
        w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        fps = float(cap.get(cv2.CAP_PROP_FPS))
        count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        fourcc_int = int(cap.get(cv2.CAP_PROP_FOURCC))
        codec = "".join(chr((fourcc_int >> (8 * i)) & 0xFF) for i in range(4)).strip("\x00 ") or None
        return {
            "width": w,
            "height": h,
            "fps": fps,
            "frame_count": count,
            "duration_seconds": round(count / fps, 3) if fps > 0 and count > 0 else 0.0,
            "codec": codec,
        }
    finally:
        cap.release()


def _copy_1080p(video_path: str, folder: str) -> Optional[str]:
    """A 1080p copy of a video larger than that, in `folder`; None for smaller videos or if it cannot be made."""
    cap = cv2.VideoCapture(video_path)
    long_side = max(cap.get(cv2.CAP_PROP_FRAME_WIDTH), cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    cap.release()
    ffmpeg_bin = shutil.which("ffmpeg")
    if long_side <= 2560 or not ffmpeg_bin:
        return None
    path = os.path.join(folder, "radar_1080p.mp4")
    try:
        subprocess.run(
            [ffmpeg_bin, "-loglevel", "error", "-y", "-i", video_path,
             "-vf", "scale=1920:1920:force_original_aspect_ratio=decrease:force_divisible_by=2:flags=area,format=yuv420p",
             "-c:v", "libx264", "-preset", "fast", "-crf", "16", "-fps_mode", "passthrough", "-an", path],
            check=True, capture_output=True, timeout=300,
        )
    except Exception as exc:
        logger.warning("Could not make a 1080p copy for the radar reader: %s", exc)
        return None
    return path


def read_radar(video_path: str, output_dir: str, manual_speed: Optional[float] = None) -> Dict[str, Any]:
    """
    The radar gun reading for a delivery.
    speed_kmh is set only for a manually supplied value or a reading the gun reader confirmed (status READ).
    A reader that is missing or fails is reported here and never fails the analysis.
    """
    stale = os.path.join(output_dir, RADAR_FRAME_FILE)
    if os.path.isfile(stale):        # a re-run must not show the previous run's frame
        os.remove(stale)
    result: Dict[str, Any] = {"status": "UNAVAILABLE", "source": "video", "speed_kmh": None, "message": None}
    if manual_speed is not None:
        result.update(status="READ", source="manual", speed_kmh=manual_speed)
        return result
    try:
        if RADAR_DIR not in sys.path:
            sys.path.append(RADAR_DIR)
        from radar_gun import read_radar_speed

        # the reader misjudges the gun's digits on 4K frames, so it gets a 1080p copy; the speed engine does not
        with tempfile.TemporaryDirectory() as folder:
            reading = read_radar_speed(_copy_1080p(video_path, folder) or video_path, output_dir=output_dir)
        result.update({k: reading.get(k) for k in (
            "status", "speed_kmh", "message", "unit", "raw_value", "frame_index", "time_s", "confidence")})
    except Exception as exc:
        logger.exception("Radar gun reading failed")
        result.update(status="ERROR", message=f"The radar gun could not be read: {exc}")
    return result


def run_v5_pipeline(
    *,
    video_path: str,
    output_dir: str,
    player_id: Optional[str] = None,
    job_id: Optional[str] = None,
    radar_speed: Optional[float] = None,
    generate_videos: bool = True,
    generate_excel: bool = True,
    url_builder: Optional[Callable[[str, str], Optional[str]]] = None,
    progress_callback: Optional[Callable[[float, str], None]] = None,
    video_postprocessor: Optional[Callable[[str], str]] = None,
    speed_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
    output_stem: Optional[str] = None,
    processed_at_override: Optional[str] = None,
    **_unused: Any,
) -> Dict[str, Any]:
    """Read the radar gun, put its number on the video, and write the JSON and Excel reports."""
    def _progress(pct: float, stage: str) -> None:
        if progress_callback is not None:
            progress_callback(pct, stage)

    _progress(5.0, "Validating input video")
    probe = validate_input_video(video_path)

    os.makedirs(output_dir, exist_ok=True)

    _progress(20.0, "Looking for a radar gun in the video")
    radar = read_radar(video_path, output_dir, radar_speed)
    speed = float(radar["speed_kmh"]) if radar.get("status") == "READ" and radar.get("speed_kmh") is not None else None
    status = "NOT_MEASURED" if speed is None else "MEASURED"
    method = "unavailable" if speed is None else "radar_gun"
    reason = None if speed is not None else (radar.get("message") or "No radar gun reading in this video.")

    # one time for this delivery: on the screen, on the video card and in the report
    processed_at = datetime.now(timezone.utc)
    if processed_at_override:      # a video made again with a typed speed keeps the date and time of the first run
        try:
            processed_at = datetime.fromisoformat(str(processed_at_override).replace("Z", "+00:00"))
            if processed_at.tzinfo is None:
                processed_at = processed_at.replace(tzinfo=timezone.utc)
        except ValueError:
            processed_at = datetime.now(timezone.utc)
    if speed_callback is not None:   # the speed is known now; the video and reports below take longer
        speed_callback({
            "partial": True,
            "status": status,
            "release_speed_kmh": speed,
            "release_time_sec": radar.get("time_s"),
            "rejection_reason": reason,
            "radar": {"status": radar.get("status")},
            "report": {"processed_at": processed_at.isoformat()},
        })

    base = os.path.splitext(os.path.basename(video_path))[0]
    stem = output_stem or f"Gun_{'NA' if speed is None else f'{speed:.2f}'}_{base}"
    json_path = os.path.join(output_dir, f"{stem}_report.json")
    excel_path = os.path.join(output_dir, f"{stem}_summary.xlsx") if generate_excel else None
    final_video: Optional[str] = None
    rendered: Optional[Dict[str, Any]] = None

    if generate_videos:
        _progress(70.0, "Rendering the video with the speed")
        normalized: Optional[str] = None
        try:
            if probe.get("needs_orientation_normalization"):
                normalized = _normalize_video_orientation(
                    video_path=video_path,
                    output_dir=output_dir,
                    rotation_deg=int(probe.get("rotation_deg") or 0),
                    fps=float(probe["fps"]),
                    upright_width=int(probe["width"]),
                    upright_height=int(probe["height"]),
                )
            final_video = os.path.join(output_dir, f"{stem}.mp4")
            frame = radar.get("frame_index")          # show the speed from the frame where the gun was read
            if frame is None and radar.get("source") == "manual":
                frame = 0                              # a typed speed has no gun frame: show it from the first frame, not only on the closing frame
            generate_final_video(
                input_video_path=normalized or video_path,
                output_video_path=final_video,
                qc_result={"status": status, "is_measured": speed is not None},
                release_speed=speed,
                fps=float(probe["fps"]),
                release_frame_index=int(frame) if frame is not None else None,
                show_delay_after_release_sec=0.0,
                custom_timestamp_str=processed_at.astimezone().strftime("%Y-%m-%d  %H:%M:%S"),
            )
            if video_postprocessor is not None:
                final_video = video_postprocessor(final_video)
            rendered = _verify_rendered_video(final_video)
        finally:
            if normalized and os.path.isfile(normalized):
                try:
                    os.remove(normalized)
                except OSError:
                    pass

    if excel_path:
        _progress(90.0, "Generating Excel summary report")
        writer = ExcelReportWriter(excel_path)
        writer.add_delivery_row({
            "filename": os.path.basename(video_path),
            "radar_speed": speed,
            "calculated_speed": speed,
            "calibration_status": "N/A",
            "final_status": status,
            "rejection_reason": reason,
        })
        writer.save()

    artifacts: Dict[str, str] = {}
    radar_frame = os.path.join(output_dir, RADAR_FRAME_FILE)
    if os.path.isfile(radar_frame):
        named_frame = os.path.join(output_dir, f"{stem}.jpg")    # the speed is in the photo's name too
        os.replace(radar_frame, named_frame)
        artifacts["radar_frame"] = named_frame

    def _url(kind: str, path: Optional[str]) -> Optional[str]:
        return url_builder(kind, path) if (url_builder and path) else None

    speed_block = {
        "speed_kmh": speed,
        "main_v5_speed_kmh": None,
        "along_pitch_average_kmh": None,
        "speed_method": method,
        "status": "valid" if speed is not None else "invalid",
        "sample_count": 0,
        "confidence": None,
        "uncertainty_kmh": None,
        "rejection_reason": reason,
        "primary_rejection_reason": reason,
    }
    video_block = {
        "input_video_url": _url("input_video", video_path),
        "annotated_video_url": _url("annotated_video", final_video),
        "fps": round(float(probe["fps"]), 3),
        "width": probe["width"],
        "height": probe["height"],
        "codec": (rendered or probe).get("codec"),
        "rendered": rendered,
    }
    outputs = {
        "annotated_video": _url("annotated_video", final_video),
        "ball_tracking_debug": None,
        "kalman_2d_debug": None,
        "kalman_3d_debug": None,
        "line_calibration_debug": None,
        "homography_debug": None,
        "release_debug": None,
        "v5_report": None,
        "json_report": _url("json_report", json_path),
        "excel_report": _url("excel_report", excel_path),
    }
    report = {
        "schema_version": "radar_1.0",
        "player_id": player_id,
        "job_id": job_id,
        "status": speed_block["status"],
        "app_status": status,
        "processed_at": processed_at.isoformat(),
        "input_filename": os.path.basename(video_path),
        "output_filename": os.path.basename(final_video) if final_video else None,
        "speed": speed_block,
        "radar": radar,
        "video": video_block,
        "outputs": outputs,
        "speed_measurement": {"release_speed": {             # read by the App Videos page
            "speed_km_h": speed, "status": status, "speed_method": method,
            "calculation_logs": [f"speed_method={method}"]}},
    }
    tmp = json_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=2, default=float)
    os.replace(tmp, json_path)

    _progress(100.0, "Analysis complete")
    return {
        "status": status,
        "v5_status": speed_block["status"],
        "speed_method": method,
        "release_speed_kmh": speed,
        "main_v5_speed_kmh": None,
        "along_pitch_average_kmh": None,
        "c1_c2_speed_kmh": None,
        "sample_count": 0,
        "uncertainty_kmh": None,
        "confidence": None,
        "qc_score": None,
        "release_time_sec": radar.get("time_s"),
        "rejection_reason": reason,
        "json_report": json_path,
        "excel_report": excel_path,
        "final_video": final_video,
        "debug_artifacts": artifacts,
        "radar": radar,
        "speed": speed_block,
        "video": video_block,
        "outputs": outputs,
        "report": report,
    }
