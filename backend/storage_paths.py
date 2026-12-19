"""
Every storage path used by the backend, and the ball numbering of uploaded videos.

    storage/input_video/<mobile_app|website>/<player_id>/ball<N>_<player_id>_<YYYYMMDD>_<HHMMSS>.<ext>
    storage/output_video/<mobile_app|website>/<player_id>/ball<N>/

Mobile app uploads use <City>/<Player name> in place of <player_id> when the player's details are known
(the id stays in the file name). Older uploads keep their <player_id> folder.

N counts one player's deliveries from 1, separately for the mobile app and the website.
Timestamps are UTC.
"""

import os
import re
import threading
from datetime import datetime, timezone
from typing import Optional, Tuple

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STORAGE_DIR = os.path.join(ROOT_DIR, "storage")

MOBILE_INPUT_DIR = os.path.join(STORAGE_DIR, "input_video", "mobile_app")
WEBSITE_INPUT_DIR = os.path.join(STORAGE_DIR, "input_video", "website")
MOBILE_OUTPUT_DIR = os.path.join(STORAGE_DIR, "output_video", "mobile_app")
WEBSITE_OUTPUT_DIR = os.path.join(STORAGE_DIR, "output_video", "website")

# Job / task state and other server data
JOBS_DIR = os.path.join(STORAGE_DIR, "app_jobs")
TASKS_DIR = os.path.join(STORAGE_DIR, "tasks")

# Earlier layout: still read (old videos and results), never used for new uploads
LEGACY_UPLOADS_DIR = os.path.join(STORAGE_DIR, "uploads")
LEGACY_RESULTS_DIR = os.path.join(STORAGE_DIR, "results")

PLAYER_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
GUEST_PLAYER_ID = "guest"

_BALL_NAME_RE = re.compile(r"^ball(\d+)(_|$)")
_BALL_FILE_RE = re.compile(r"^ball(\d+)_")
_reserve_lock = threading.Lock()


def website_player_id(pid: Optional[str]) -> Optional[str]:
    """Player ID of a website request: "guest" when blank, None when invalid."""
    pid = (pid or "").strip()
    if not pid:
        return GUEST_PLAYER_ID
    return pid if PLAYER_ID_RE.match(pid) else None


def _highest_ball(folder: str) -> int:
    if not os.path.isdir(folder):
        return 0
    matches = (_BALL_NAME_RE.match(name) for name in os.listdir(folder))
    return max((int(m.group(1)) for m in matches if m), default=0)


def reserve_ball_file(input_player_dir: str, output_player_dir: str, player_id: str, ext: str) -> Tuple[int, str]:
    """Creates the empty input file of the player's next ball and returns (N, path).

    The lock makes choosing N and creating the file one step, so two uploads never share a number.
    """
    with _reserve_lock:
        os.makedirs(input_player_dir, exist_ok=True)
        number = 1 + max(_highest_ball(input_player_dir), _highest_ball(output_player_dir))
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        path = os.path.join(input_player_dir, f"ball{number}_{player_id}_{stamp}{ext}")
        with open(path, "xb"):
            pass
    return number, path


def ball_folder(video_path: str) -> Optional[str]:
    """"ball<N>" for a file named ball<N>_..., else None."""
    match = _BALL_FILE_RE.match(os.path.basename(video_path))
    return f"ball{match.group(1)}" if match else None


def _clean_part(text: str) -> str:
    """A name safe to use as a folder: letters, numbers, spaces, '-' and '_' only."""
    text = re.sub(r"[^\w\- ]+", "", str(text or ""), flags=re.UNICODE)
    return re.sub(r"\s+", " ", text).strip(" ._-")[:60]


def _holds_other_player(folder: str, player_id: str) -> bool:
    """True when the folder already has balls of a different player (two players with the same name)."""
    if not os.path.isdir(folder):
        return False
    for name in os.listdir(folder):
        match = re.match(r"^ball\d+_(.+?)_\d{8}_\d{6}\.", name)
        if match and match.group(1) != player_id:
            return True
    return False


def player_folder(city: str, name: str, player_id: str, *roots: str) -> str:
    """"<City>/<Player name>" (relative) for a player, or just the player_id when the name is unknown.

    A name already used by another player in the same city gets "_<player_id>" added.
    """
    name = _clean_part(name)
    if not name:
        return player_id
    city = _clean_part(city).title() or "City not known"      # "BHOPAL" and "bhopal" are one folder
    folder = os.path.join(city, name)
    if any(_holds_other_player(os.path.join(root, folder), player_id) for root in roots):
        folder = os.path.join(city, f"{name}_{player_id}")
    return folder
