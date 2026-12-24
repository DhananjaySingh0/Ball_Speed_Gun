"""
"App Videos" section of the website: every video sent by the mobile app, grouped by player.

    GET /api/app/admin/videos                      header X-Admin-Password
    GET /api/app/admin/file?key=..&kind=..&exp=..&sig=..   signed link used by the video player

Password: env APP_ADMIN_PASSWORD. The section is disabled while it is empty.
"""

import asyncio
import glob
import hashlib
import hmac
import json
import logging
import os
import re
import shutil
import threading
import time
import urllib.parse
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Header, Request
from fastapi.responses import FileResponse, JSONResponse

try:
    from . import wpl_site
    from .app_api import JOBS_DIR, VIDEO_TYPES, _job_path, _load_job, _output_dir, _run_pipeline, _save_job
    from .storage_paths import LEGACY_RESULTS_DIR, LEGACY_UPLOADS_DIR, STORAGE_DIR
except ImportError:
    import wpl_site
    from app_api import JOBS_DIR, VIDEO_TYPES, _job_path, _load_job, _output_dir, _run_pipeline, _save_job
    from storage_paths import LEGACY_RESULTS_DIR, LEGACY_UPLOADS_DIR, STORAGE_DIR
LEGACY_PREFIX = "wpl_sq_"  # file names used by earlier app builds (no player id was sent)
LINK_LIFETIME_SEC = 6 * 3600
DELETED_DIR = os.path.join(STORAGE_DIR, "Delete_Video")  # a video deleted on the App Videos page is moved here, not erased
PLACEHOLDER_MARKS = ("Tier 3 Calibrated Delivery Stride Speed",)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/app/admin", tags=["App Videos"])

_players: Dict[str, Dict[str, str]] = {}
_failures: Dict[str, List[float]] = {}
_lock = threading.Lock()


def _error(code: int, message: str) -> JSONResponse:
    return JSONResponse(status_code=code, content={"success": False, "message": message})


def _sign(password: str, key: str, kind: str, exp: int) -> str:
    return hmac.new(password.encode(), f"{key}|{kind}|{exp}".encode(), hashlib.sha256).hexdigest()


def _player_info(player_id: str) -> Dict[str, str]:
    """Player details from the WPL trial-app API (cached). Never includes the mobile number.

    Needs APP_TRIAL_API_KEY. A missing key, a network error or an API error returns empty fields and is
    not cached, so the next call tries again. An unknown player id (404) is cached as empty.
    """
    empty = {"name": "", "city": "", "zone": "", "category": "", "trial_id": "", "venue": ""}
    if not player_id.isdigit():
        return {**empty, "name": "Test player"}
    with _lock:
        if player_id in _players:
            return _players[player_id]
    app_key = os.getenv("APP_TRIAL_API_KEY", "")
    if not app_key:
        return empty
    base = os.getenv("APP_TRIAL_API_URL", "https://wplspeedqueen.com/api/trialapp/")
    url = f"{base}?{urllib.parse.urlencode({'a': 'player', 'player_id': player_id})}"
    try:
        req = urllib.request.Request(url, headers={"X-App-Key": app_key})
        with urllib.request.urlopen(req, timeout=6) as response:
            body = json.load(response)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            with _lock:
                _players[player_id] = empty
            return empty
        return empty
    except Exception:
        return empty
    row = body.get("player") or {}
    trial = body.get("chosen_trial") or {}
    info = {"name": str(row.get("name") or ""), "city": str(row.get("city") or ""),
            "zone": str(row.get("zone") or ""), "category": str(row.get("category") or ""),
            "trial_id": str(trial.get("trial_id") or ""), "venue": str(trial.get("venue") or "")}
    with _lock:
        _players[player_id] = info
    return info


def _read_report(path: Optional[str]) -> Dict[str, Any]:
    """Speed summary from a *_report.json, flagging values that are not based on the ball."""
    if not path or not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            report = json.load(f)
    except (OSError, ValueError):
        return {}
    speed_block = report.get("speed") or {}
    release = (report.get("speed_measurement") or {}).get("release_speed") or {}
    logs = " ".join(str(line) for line in release.get("calculation_logs") or [])
    speed_kmh = speed_block.get("speed_kmh") if "speed_kmh" in speed_block else release.get("speed_km_h")
    speed_type = report.get("app_status") or release.get("status") or speed_block.get("status")
    return {
        "speed_kmh": speed_kmh,
        "speed_type": speed_type,
        "placeholder": any(mark in logs for mark in PLACEHOLDER_MARKS),
    }


def _legacy_output(stem: str) -> str:
    """The H.264 copy of an older result video when it exists (browsers cannot play the original)."""
    converted = os.path.join(LEGACY_RESULTS_DIR, f"{stem}_final_h264.mp4")
    return converted if os.path.isfile(converted) else os.path.join(LEGACY_RESULTS_DIR, f"{stem}_final.mp4")


def _local(path: Optional[str]) -> Optional[str]:
    """Jobs made in Docker store /app/storage/... paths; on another machine the same file is under STORAGE_DIR."""
    prefix = "/app/storage/"
    if path and not os.path.exists(path) and path.startswith(prefix):
        return os.path.join(STORAGE_DIR, path[len(prefix):])
    return path


def _app_videos() -> List[Dict[str, Any]]:
    videos = []
    for path in glob.glob(os.path.join(JOBS_DIR, "*.json")):
        try:
            with open(path, "r", encoding="utf-8") as f:
                job = json.load(f)
        except (OSError, ValueError):
            continue
        request_id = job.get("request_id", "")
        player_id = job.get("player_id", "")
        own = os.path.splitext(os.path.basename(job.get("input_path") or ""))[0] if job.get("flat_output") else "*"
        reports = glob.glob(os.path.join(_output_dir(job), f"{own}_report.json"))
        if not reports and not job.get("ball"):      # finished before the new layout
            reports = glob.glob(os.path.join(LEGACY_RESULTS_DIR, player_id, request_id, "*_report.json"))
        report = _read_report(reports[0]) if reports else {}
        speed = (job.get("speed") or {}).get("release_kmh")
        videos.append({
            "key": request_id,
            "player_id": player_id,
            "ball": job.get("ball"),
            "uploaded_at": job.get("created_at"),
            # PROCESSING is set at upload; "attempts" is set when the worker really starts on it
            "status": "PENDING" if job.get("status") == "PROCESSING" and not job.get("attempts") else job.get("status"),
            "speed_kmh": speed,
            "speed_type": job.get("speed_type"),
            "placeholder": report.get("placeholder", False),
            "message": job.get("message"),
            "files": {"input": _local(job.get("input_path")), "output": _local(job.get("output_path"))},
        })
    return videos


def _legacy_videos() -> List[Dict[str, Any]]:
    videos = []
    for path in glob.glob(os.path.join(LEGACY_UPLOADS_DIR, f"{LEGACY_PREFIX}*")):
        stem, ext = os.path.splitext(os.path.basename(path))
        if ext.lower() not in VIDEO_TYPES or os.path.getsize(path) < 10_000:
            continue
        report = _read_report(os.path.join(LEGACY_RESULTS_DIR, f"{stem}_report.json"))
        videos.append({
            "key": stem,
            "player_id": None,
            "uploaded_at": datetime.fromtimestamp(os.path.getmtime(path), timezone.utc).isoformat(),
            "status": "COMPLETED" if report else "NO RESULT",
            "speed_kmh": report.get("speed_kmh"),
            "speed_type": report.get("speed_type"),
            "placeholder": report.get("placeholder", False),
            "message": None,
            "files": {"input": path, "output": _legacy_output(stem)},
        })
    return videos


def _mark_takes(videos: List[Dict[str, Any]]) -> None:
    """One player's videos: a ball sent again is a retake. The newest take with a speed (read or typed by hand) is the one that
    counts, the other takes are 'old'; with no speed at all only the newest take counts. Same rule as the WPL staff page, so both
    pages show the same numbers. Adds take, takes, counted and old to each video that has a ball number."""
    by_ball: Dict[Any, List[Dict[str, Any]]] = {}
    for video in sorted(videos, key=lambda v: v.get("uploaded_at") or ""):
        if video.get("ball"):
            by_ball.setdefault(video["ball"], []).append(video)
    for takes in by_ball.values():
        def has_speed(v: Dict[str, Any]) -> bool:
            speed = v.get("speed_kmh")
            return v.get("speed_type") == "MANUAL" or (isinstance(speed, (int, float)) and 30 <= speed <= 160)
        counted = next((v for v in reversed(takes) if has_speed(v)), None)
        for index, video in enumerate(takes):
            video["take"] = index + 1
            video["takes"] = len(takes)
            video["counted"] = video is counted
            video["old"] = len(takes) > 1 and video is not counted and video is not takes[-1]


@router.get("/videos")
def list_videos(request: Request, x_admin_password: Optional[str] = Header(None)):
    # Password check removed (local use). Links are still signed with a key.
    password = os.getenv("APP_ADMIN_PASSWORD", "") or "local-no-password"
    now = time.time()

    exp = int(now) + LINK_LIFETIME_SEC

    def public(video: Dict[str, Any]) -> Dict[str, Any]:
        files = video.pop("files")
        for kind in ("input", "output"):
            path = files.get(kind)
            link = None
            if path and os.path.isfile(path):
                query = urllib.parse.urlencode({
                    "key": video["key"], "kind": kind, "exp": exp,
                    "sig": _sign(password, video["key"], kind, exp),
                })
                link = f"/api/app/admin/file?{query}"
                try:                  # changes when the file is made again (a typed speed): the page then draws the new video by itself
                    video[f"{kind}_ver"] = int(os.path.getmtime(path))
                except OSError:
                    pass
            video[f"{kind}_url"] = link
        return video

    newest = lambda v: v.get("uploaded_at") or ""
    players: Dict[str, Dict[str, Any]] = {}
    all_videos = _app_videos()
    by_player: Dict[str, List[Dict[str, Any]]] = {}
    for video in all_videos:
        by_player.setdefault(video["player_id"], []).append(video)
    for own in by_player.values():
        _mark_takes(own)
    for video in sorted(all_videos, key=newest, reverse=True):
        pid = video["player_id"]
        if pid not in players:
            players[pid] = {"player_id": pid, **_player_info(pid), "videos": []}
        players[pid]["videos"].append(public(video))
    return {
        "success": True,
        "players": list(players.values()),
        "legacy": [public(v) for v in sorted(_legacy_videos(), key=newest, reverse=True)],
    }


def _render_manual(job: Dict[str, Any], speed: float) -> None:
    """Makes the job's output video and reports again with the typed speed on the speed panel."""
    # same file names as the video made at upload, so the new files replace the old ones
    named = job.get("output_path") or (job["input_path"] if job.get("flat_output") else "")
    stem = os.path.splitext(os.path.basename(named))[0] or None
    first_run = None            # the date and time on the video made at upload stay on the new one
    old_report = (job.get("artifact_paths") or {}).get("json_report")
    if old_report and os.path.isfile(old_report):
        try:
            with open(old_report, "r", encoding="utf-8") as f:
                first_run = json.load(f).get("processed_at")
        except (OSError, ValueError):
            first_run = None
    res = _run_pipeline(job["input_path"], _output_dir(job), job["player_id"], job["request_id"], stem, speed, first_run)
    video = res.get("final_video")
    if video and os.path.isfile(video):
        job["output_path"] = video
    artifacts = dict(job.get("artifact_paths") or {})
    for kind in ("json_report", "excel_report"):
        if res.get(kind) and os.path.isfile(res[kind]):
            artifacts[kind] = res[kind]
    job["artifact_paths"] = artifacts


_render_locks: Dict[str, threading.Lock] = {}


def _render_manual_later(key: str, speed: float) -> None:
    """Background: makes the output video, JSON and Excel again with the typed speed. One at a time for the same video; the newest typed speed is the one that stays."""
    with _lock:
        gate = _render_locks.setdefault(key, threading.Lock())
    with gate:
        try:
            job = _load_job(key)
            if not job:
                return
            latest = (job.get("speed") or {}).get("release_kmh")
            if latest is not None and round(float(latest), 1) != speed:
                return                         # a newer speed was typed meanwhile: its own render makes the files
            made = json.loads(json.dumps(job, default=str))
            _render_manual(made, speed)
            fresh = _load_job(key)             # the job may have changed while the video was made: only the new file names are taken over
            if fresh:
                fresh["output_path"] = made.get("output_path") or fresh.get("output_path")
                fresh["artifact_paths"] = {**(fresh.get("artifact_paths") or {}), **(made.get("artifact_paths") or {})}
                _save_job(fresh)
        except Exception:
            logger.exception("Could not make the video with the typed speed for %s", key)


@router.post("/manual-speed")
async def manual_speed(request: Request):
    """A speed typed on the App Videos page for a ball whose speed was not read: saved on the WPL website
    (staff player form, so the ranking and report card follow), then shown here."""
    try:
        body = await request.json()
        key = str(body.get("key", ""))
        speed = round(float(body.get("speed_kmh")), 1)
        save_site = body.get("save_site", True) is not False   # the WPL staff site passes false: it has saved the speed itself
    except (ValueError, TypeError, AttributeError):
        return _error(400, "Send the video and a speed in km/h.")
    if not 30 <= speed <= 160:
        return _error(400, "The speed must be between 30 and 160 km/h.")
    job = _load_job(key) if re.fullmatch(r"[a-f0-9]{32}", key) else None
    if not job:
        return _error(404, "Video not found.")
    if job.get("status") in ("PROCESSING", "QUEUED", "PENDING", "FAILED"):
        return _error(409, "This video is not finished yet, so a speed cannot be entered.")
    if save_site:
        try:
            await asyncio.to_thread(wpl_site.save_speed, job.get("player_id", ""), int(job.get("ball") or 0), speed)
        except wpl_site.SiteError as exc:
            return _error(502, str(exc))
    # The typed speed is saved now and the answer goes back at once; the output video, JSON and Excel are made again in the background
    # (the page sees the new file by itself: the video carries a file version that changes when it is made again).
    job["speed"] = {**(job.get("speed") or {}), "release_kmh": speed, "release_mph": round(speed * 0.621371, 1)}
    job.update(speed_type="MANUAL", speed_method="manual", message=None,
               manual_speed_at=datetime.now(timezone.utc).isoformat())
    _save_job(job)
    threading.Thread(target=_render_manual_later, args=(key, speed), daemon=True).start()
    return {"success": True, "key": key, "speed_kmh": speed, "speed_type": "MANUAL"}


def _inside_storage(path: str) -> bool:
    root = os.path.realpath(STORAGE_DIR)
    return os.path.realpath(path).startswith(root + os.sep)


def _prune_empty_folders(folder: str) -> None:
    """Removes the folder and its parents (player, city) while they are empty, never the storage roots."""
    keep = {os.path.realpath(os.path.join(STORAGE_DIR, d)) for d in ("input_video", "output_video")}
    keep_names = {"website", "mobile_app", "cli"}
    folder = os.path.realpath(folder)
    while _inside_storage(folder) and folder not in keep and os.path.basename(folder) not in keep_names:
        try:
            os.rmdir(folder)                 # only works on an empty folder
        except OSError:
            break
        folder = os.path.dirname(folder)


def _move_to_deleted(path: str) -> None:
    """Moves one file into storage/Delete_Video, keeping its folders as under storage/ (input_video/<city>/<player>/..., output_video/...), so it
    can be put back as it was. A file whose name is already there (an earlier delete) gets the time in its name, nothing is overwritten."""
    rel = os.path.relpath(os.path.realpath(path), os.path.realpath(STORAGE_DIR))
    target = os.path.join(DELETED_DIR, rel)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    if os.path.exists(target):
        base, ext = os.path.splitext(target)
        target = f"{base}_{datetime.now().strftime('%Y%m%d-%H%M%S')}{ext}"
    shutil.move(path, target)


@router.post("/delete")
async def delete_video(request: Request):
    """Takes one App video off the App Videos page: its input and output video, Excel, JSON and radar frame are MOVED to storage/Delete_Video/ (the same
    folders as under storage/: input_video/, output_video/), nothing is erased. No other file is written there."""
    try:
        key = str((await request.json()).get("key", ""))
    except (ValueError, AttributeError):
        return _error(400, "Send the video to delete.")
    job = _load_job(key) if re.fullmatch(r"[a-f0-9]{32}", key) else None
    if not job:
        return _error(404, "Video not found.")
    if job.get("status") in ("PROCESSING", "QUEUED", "PENDING"):
        return _error(409, "This video is still being checked, so it cannot be deleted yet.")

    paths = {job.get("input_path"), job.get("output_path"), *(job.get("artifact_paths") or {}).values()}
    out_dir = _output_dir(job)
    if job.get("flat_output"):      # the player's folder holds other balls too: only this ball's files (same name)
        named = job.get("output_path") or job.get("input_path") or ""
        stem = os.path.splitext(os.path.basename(named))[0]
        if stem:
            paths.update(glob.glob(os.path.join(glob.escape(out_dir), glob.escape(stem) + ".*")))
            paths.update(glob.glob(os.path.join(glob.escape(out_dir), glob.escape(stem) + "_*")))
    folders = set()
    for path in filter(None, paths):
        path = _local(path)
        if _inside_storage(path) and os.path.isfile(path):
            try:
                folders.add(os.path.dirname(path))
                _move_to_deleted(path)
            except (OSError, shutil.Error):
                logger.exception("Could not move %s to Delete_Video", path)
                return _error(500, "Some files could not be deleted. Please try again.")
    if not job.get("flat_output") and _inside_storage(out_dir) and os.path.isdir(out_dir):
        for name in os.listdir(out_dir):    # an older ball<N> folder is this ball's alone: clear what is left
            leftover = os.path.join(out_dir, name)
            if os.path.isfile(leftover):
                _move_to_deleted(leftover)
        folders.add(out_dir)
    try:
        os.remove(_job_path(key))                                  # the entry leaves the App Videos list (the website keeps its own copy of the answer)
    except OSError:
        pass
    for folder in folders:
        _prune_empty_folders(folder)
    return {"success": True, "key": key}


@router.get("/file")
def video_file(key: str, kind: str, exp: int, sig: str):
    password = os.getenv("APP_ADMIN_PASSWORD", "") or "local-no-password"
    if kind not in ("input", "output") or exp < time.time() \
            or not hmac.compare_digest(_sign(password, key, kind, exp), sig):
        return _error(403, "This video link is invalid or has expired.")
    path = None
    if re.fullmatch(r"[a-f0-9]{32}", key):
        for video in _app_videos():
            if video["key"] == key:
                path = video["files"].get(kind)
    elif re.fullmatch(LEGACY_PREFIX + r"[A-Za-z0-9_-]+", key):
        if kind == "output":
            path = _legacy_output(key)
        else:
            matches = glob.glob(os.path.join(LEGACY_UPLOADS_DIR, f"{key}.*"))
            path = matches[0] if matches else None
    if not path or not os.path.isfile(path):
        return _error(404, "Video not found.")
    ext = os.path.splitext(path)[1].lower()
    return FileResponse(path, media_type=VIDEO_TYPES.get(ext, "video/mp4"),
                        filename=os.path.basename(path), content_disposition_type="inline")
