"""Saves a ball speed on the WPL website the way a staff member does: logs in to the staff panel and submits the
player page's own ball form (staff/player.php), so the ranking and the report card follow. Standard library only.

Needs WPL_SITE_URL, WPL_SITE_USER and WPL_SITE_PASSWORD (a staff account that may see the player's city; an admin sees all).
"""

import html
import http.cookiejar
import os
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from typing import Optional

_lock = threading.Lock()
_opener: Optional[urllib.request.OpenerDirector] = None


class SiteError(Exception):
    """A problem in plain words, safe to show to the person using the page."""


def _config():
    url = os.getenv("WPL_SITE_URL", "").strip().rstrip("/")
    user = os.getenv("WPL_SITE_USER", "").strip()
    password = os.getenv("WPL_SITE_PASSWORD", "")
    if not (url and user and password):
        raise SiteError("The website is not connected: set WPL_SITE_URL, WPL_SITE_USER and WPL_SITE_PASSWORD on the server.")
    return url, user, password


def _csrf(page: str) -> str:
    match = re.search(r'name="csrf"\s+value="([^"]+)"', page)
    if not match:
        raise SiteError("The website page did not look as expected.")
    return html.unescape(match.group(1))


def _fetch(opener, url: str, data: Optional[dict] = None) -> str:
    body = urllib.parse.urlencode(data).encode() if data is not None else None
    try:
        with opener.open(urllib.request.Request(url, data=body), timeout=20) as response:
            return response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        raise SiteError(f"The website answered with error {exc.code}.")
    except Exception:
        raise SiteError("The website could not be reached. Try again in a moment.")


def _login(base: str, user: str, password: str):
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    page = _fetch(opener, base + "/staff/login.php")
    after = _fetch(opener, base + "/staff/login.php", {"csrf": _csrf(page), "username": user, "password": password})
    if 'name="password"' in after:
        raise SiteError("The website did not accept the staff login. Check WPL_SITE_USER and WPL_SITE_PASSWORD.")
    return opener


def save_speed(player_id: str, ball: int, speed: float) -> None:
    """Types the speed of one ball (1-3) of a player on the website. Raises SiteError with a plain message when it did not save."""
    global _opener
    if not str(player_id).isdigit() or ball not in (1, 2, 3):
        raise SiteError("This video has no player number or ball number, so it cannot be saved on the website.")
    base, user, password = _config()
    with _lock:
        for attempt in (1, 2):                      # a second try logs in again when the session had ended
            if _opener is None:
                _opener = _login(base, user, password)
            try:
                page = _fetch(_opener, f"{base}/staff/player.php?id={int(player_id)}")
            except SiteError as exc:
                if "error 404" in str(exc):
                    raise SiteError("The website does not show this player (not found, or not in the staff account's city).")
                raise
            if 'name="password"' in page:           # sent back to the login page
                _opener = None
                continue
            if 'name="action" value="ball"' not in page:
                raise SiteError("The website does not show this player (not found, or not in the staff account's city).")
            after = _fetch(_opener, f"{base}/staff/player.php?id={int(player_id)}", {
                "csrf": _csrf(page), "action": "ball", "id": int(player_id), "ball_no": ball, "speed": f"{speed:.1f}", "note": "",
            })
            if re.search(rf"B{ball} saved", after):
                return
            error = re.search(r'class="sflash err"[^>]*>(.*?)</', after, re.S)
            raise SiteError(html.unescape(re.sub(r"<[^>]+>", "", error.group(1))).strip() if error else "The website did not save the speed.")
        raise SiteError("The website did not accept the staff login. Check WPL_SITE_USER and WPL_SITE_PASSWORD.")
