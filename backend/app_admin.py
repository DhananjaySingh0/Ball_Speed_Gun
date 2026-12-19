"""
"App Videos" section of the website: every video sent by the mobile app, grouped by player.

    GET /api/app/admin/videos                      header X-Admin-Password
    POST /api/app/admin/manual-speed               JSON {"key": "...", "speed_kmh": 112.5}
    GET /api/app/admin/file?key=..&kind=..&exp=..&sig=..   signed link used by the video player

Password: env APP_ADMIN_PASSWORD. The section is disabled while it is empty.
"""

import glob
import hashlib
import hmac
import asyncio
import json
import os
import re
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
    from .app_api import JOBS_DIR, VIDEO_TYPES, _load_job, _output_dir, _save_job
    from .storage_paths import LEGACY_RESULTS_DIR, LEGACY_UPLOADS_DIR, STORAGE_DIR
except ImportError:
    from app_api import JOBS_DIR, VIDEO_TYPES, _load_job, _output_dir, _save_job
    from storage_paths import LEGACY_RESULTS_DIR, LEGACY_UPLOADS_DIR, STORAGE_DIR
LEGACY_PREFIX = "wpl_sq_"  # file names used by earlier app builds (no player id was sent)
LINK_LIFETIME_SEC = 6 * 3600
PLACEHOLDER_MARKS = ("Tier 3 Calibrated Delivery Stride Speed",)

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
        reports = glob.glob(os.path.join(_output_dir(job), "*_report.json"))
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
            video[f"{kind}_url"] = link
        return video

    newest = lambda v: v.get("uploaded_at") or ""
    players: Dict[str, Dict[str, Any]] = {}
    for video in sorted(_app_videos(), key=newest, reverse=True):
        pid = video["player_id"]
        if pid not in players:
            players[pid] = {"player_id": pid, **_player_info(pid), "videos": []}
        players[pid]["videos"].append(public(video))
    return {
        "success": True,
        "players": list(players.values()),
        "legacy": [public(v) for v in sorted(_legacy_videos(), key=newest, reverse=True)],
    }


def _send_to_site(request_id: str, speed: float) -> Optional[str]:
    """Gives a typed speed to the WPL website (api/trialapp ?a=manual_speed), which saves it for the ranking and report card.

    Needs WPL_SITE_API_URL (e.g. https://example.com/api/trialapp/) and WPL_SITE_APP_KEY (the app_key of wpl2-secrets/app.php).
    Returns a plain-words problem, or None when the website saved the speed.
    """
    base = os.getenv("WPL_SITE_API_URL", "").strip()
    app_key = os.getenv("WPL_SITE_APP_KEY", "").strip()
    if not base or not app_key:
        return "The website is not connected: set WPL_SITE_API_URL and WPL_SITE_APP_KEY on the server."
    data = urllib.parse.urlencode({"request_id": request_id, "speed_kmph": speed}).encode()
    req = urllib.request.Request(base.rstrip("/") + "/?a=manual_speed", data=data, headers={"X-App-Key": app_key})
    try:
        with urllib.request.urlopen(req, timeout=15) as response:
            return None if 200 <= response.status < 300 else "The website did not take the speed."
    except urllib.error.HTTPError as exc:
        try:
            message = json.loads(exc.read().decode()).get("message")
        except Exception:
            message = None
        return f"The website said: {message}" if message else f"The website did not take the speed (error {exc.code})."
    except Exception:
        return "The website could not be reached. Try again in a moment."


@router.post("/manual-speed")
async def manual_speed(request: Request):
    """Types in the speed of a ball whose speed the system could not read (no password, like the list)."""
    try:
        body = await request.json()
        key = str(body.get("key", ""))
        speed = round(float(body.get("speed_kmh")), 1)
    except (ValueError, TypeError, AttributeError):
        return _error(400, "Send the video key and a speed in km/h.")
    if not 30 <= speed <= 160:
        return _error(400, "The speed must be between 30 and 160 km/h.")
    job = _load_job(key) if re.fullmatch(r"[a-f0-9]{32}", key) else None
    if not job:
        return _error(404, "Video not found.")
    if job.get("status") in ("PROCESSING", "QUEUED", "PENDING", "FAILED"):
        return _error(409, "This video is not finished yet, so a speed cannot be entered.")
    if (job.get("speed") or {}).get("release_kmh") and job.get("speed_type") != "MANUAL":
        return _error(409, "This video already has a speed read by the system.")
    # The ranking lives on the WPL website: send it the speed first, and save here only when it took it.
    problem = await asyncio.to_thread(_send_to_site, key, speed)
    if problem:
        return _error(502, problem)
    job["speed"] = {**(job.get("speed") or {}), "release_kmh": speed, "release_mph": round(speed * 0.621371, 1)}
    job.update(speed_type="MANUAL", speed_method="manual", message=None,
               manual_speed_at=datetime.now(timezone.utc).isoformat())
    _save_job(job)
    return {"success": True, "key": key, "speed_kmh": speed, "speed_type": "MANUAL"}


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
