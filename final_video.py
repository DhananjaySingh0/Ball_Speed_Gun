"""
Final Processed Video Generator.
Produces clean, broadcast-ready output video showing ONLY:
  1. Date and time.
  2. The bowling speed badge, drawn like the one on the website's player.

STRICT VISUAL CONSTRAINTS:
- The speed badge is positioned in the upper-left region (not touching the top edge, not in the middle-left).
- Strictly OMITS ball markers, bounding boxes, frame counters, calibration lines, and diagnostic labels.
- Freezes the final frame for a configurable duration (default 1.5s) to allow viewer comprehension.
- Independent of detection and optimization pipelines (operates on plain data dicts or result objects).
"""

from typing import Optional, Tuple, Dict, Any, Union
import datetime
import math
import os
import shutil
import subprocess
import sys
import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

FONT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "fonts")   # the website's fonts


class FinalVideoRenderer:
    """
    Renders clean broadcast-style speed telemetry graphics onto video frames.
    """

    def __init__(
        self,
        freeze_seconds: float = 1.5,
        margin_left_ratio: float = 0.035,   # ~67px at 1080p
        margin_top_ratio: float = 0.065,    # ~70px at 1080p (safe broadcast margin, not touching top)
        badge_width_ratio: float = 0.170,   # ~326px at 1080p
        badge_height_ratio: float = 0.090   # ~97px at 1080p
    ):
        self.freeze_sec = max(0.0, float(freeze_seconds))
        self.ml_ratio = margin_left_ratio
        self.mt_ratio = margin_top_ratio
        self.bw_ratio = badge_width_ratio
        self.bh_ratio = badge_height_ratio
        self._panel_key = None
        self._panel = None

    def compute_badge_rect(self, frame_w: int, frame_h: int) -> Tuple[int, int, int, int]:
        """Computes resolution-independent upper-left badge coordinates."""
        bx = int(round(frame_w * self.ml_ratio))
        by = int(round(frame_h * self.mt_ratio))
        bw = max(240, int(round(frame_w * self.bw_ratio)))
        bh = max(80, int(round(frame_h * self.bh_ratio)))
        return bx, by, bw, bh

    def render_badge(
        self,
        frame: np.ndarray,
        speed_text: str,
        timestamp_str: str,
        is_measured: bool = True,
        status: str = "MEASURED"
    ) -> np.ndarray:
        """
        Overlays the same speed badge the website shows on its player, with the date and time at the bottom:
          meter / <speed> KM/H / date and time
        The panel is sized from the text, so it always fits landscape, portrait and 4K videos.
        """
        h, w = frame.shape[:2]
        key = (w, h, speed_text, timestamp_str, is_measured)
        if key != self._panel_key:        # the badge is the same on every frame: draw it once
            self._panel_key, self._panel = key, _draw_panel(w, h, speed_text, timestamp_str, is_measured)
        panel = self._panel

        bx, by, _, _ = self.compute_badge_rect(w, h)
        ph, pw = min(panel.shape[0], h), min(panel.shape[1], w)
        bx = max(0, min(bx, w - pw))
        by = max(0, min(by, h - ph))

        out_frame = frame.copy()
        area = out_frame[by:by + ph, bx:bx + pw]
        alpha = panel[:ph, :pw, 3:].astype(np.float32) / 255.0
        area[:] = (panel[:ph, :pw, 2::-1] * alpha + area * (1.0 - alpha) + 0.5).astype(np.uint8)
        return out_frame


def _draw_panel(frame_w: int, frame_h: int, speed_text: str, timestamp_str: str, is_measured: bool) -> np.ndarray:
    """The meter card as an RGBA picture. Sizes are the website's CSS pixels (style.css .live-badge-*)."""
    k = max(1.0, 1.8 * max(frame_w, frame_h) / 1920.0)     # video pixels per CSS pixel
    u = k * 2                                               # drawn twice as large, then shrunk (smooth edges)
    ink, muted, pink, bright, purple = "#1c1630", "#6a6678", "#c40075", "#ec008c", "#5a189a"

    def font(size: float, weight: str) -> ImageFont.FreeTypeFont:
        f = ImageFont.truetype(os.path.join(FONT_DIR, "Inter.ttf"), max(1, int(round(size * u))))
        f.set_variation_by_name(weight)
        return f

    has_speed = speed_text.endswith(" km/h")
    message = font(14, "ExtraBold")
    pw = int(round(max(140 * u, 0 if has_speed else message.getlength(speed_text) + 24 * u)))
    ph = int(round((106 if has_speed else 48) * u))

    box = Image.new("RGBA", (pw, ph), (0, 0, 0, 0))
    draw = ImageDraw.Draw(box)
    draw.rounded_rectangle((0, 0, pw - 1, ph - 1), radius=int(round(12 * u)),
                           fill="#fff0f8", outline="#f6c9e1", width=max(1, int(round(u))))
    cx = pw / 2

    def centred(text: str, y: float, f: ImageFont.FreeTypeFont, colour: str) -> None:
        draw.text((cx, y * u), text, font=f, fill=colour, anchor="mm")

    def dot(x: float, y: float, r: float, colour: str) -> None:
        draw.ellipse((x - r, y - r, x + r, y + r), fill=colour)

    if not has_speed:
        centred(speed_text, 17, message, ink)
        centred(timestamp_str, 36, font(9, "Medium"), "#000000")
    else:
        speed = float(speed_text[:-5])
        top = max(160, math.ceil(speed / 20) * 20)
        share = min(1.0, max(0.0, speed / top))

        cy, r, thick = 42 * u, 32 * u, 5 * u               # the meter: a half circle
        outer = r + thick / 2
        for end, colour in ((360, "#f6c9e1"), (180 + 180 * share, bright)):
            draw.arc((cx - outer, cy - outer, cx + outer, cy + outer), 180, end, fill=colour, width=int(round(thick)))
            for angle in (180, end):                        # rounded ends
                dot(cx + r * math.cos(math.radians(angle)), cy + r * math.sin(math.radians(angle)), thick / 2, colour)
        angle = math.radians(180 + 180 * share)
        draw.line((cx, cy, cx + 25 * u * math.cos(angle), cy + 25 * u * math.sin(angle)),
                  fill=purple, width=max(1, int(round(1.5 * u))))
        dot(cx, cy, 3 * u, purple)
        small = font(6, "Medium")
        draw.text((cx - r, 48 * u), "0", font=small, fill=muted, anchor="mm")
        draw.text((cx + r, 48 * u), str(top), font=small, fill=muted, anchor="mm")

        centred(speed_text[:-5], 63, font(24, "Black"), ink)
        centred("KM/H", 81, font(9, "ExtraBold"), pink)
        centred(timestamp_str, 96, font(9, "Medium"), "#000000")

    return np.array(box.resize((max(1, pw // 2), max(1, ph // 2)), Image.LANCZOS))


def generate_final_video(
    input_video_path: str,
    output_video_path: str,
    qc_result: Union[Any, Dict[str, Any], bool],
    release_speed: Optional[Union[Any, Dict[str, Any], float]] = None,
    fps: float = 60.0,
    freeze_last_frame_seconds: float = 1.5,
    custom_timestamp_str: Optional[str] = None,
    release_frame_index: Optional[int] = None,
    show_delay_after_release_sec: float = 1.0,
    message_override: Optional[str] = None
) -> str:
    """
    Renders the broadcast final video showing ONLY bowling speed and date/time.
    Supports decoupled inputs (dataclass objects, dicts, or raw values).
    """
    os.makedirs(os.path.dirname(os.path.abspath(output_video_path)), exist_ok=True)
    cap = cv2.VideoCapture(input_video_path)
    if not cap.isOpened():
        raise IOError(f"Could not open input video: {input_video_path}")

    writer = None
    try:
        orig_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        orig_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        in_fps = float(cap.get(cv2.CAP_PROP_FPS))
        out_fps = in_fps if in_fps > 0 else fps

        # Standardize ultra-high-res 4K videos (>1920px) to 1080p for web compatibility and fast rendering
        if max(orig_w, orig_h) > 1920:
            scale = 1920.0 / max(orig_w, orig_h)
            w = int(round(orig_w * scale))
            h = int(round(orig_h * scale))
        else:
            w, h = orig_w, orig_h

        used_codec = "mp4v"
        codecs = ["mp4v"] if sys.platform == "win32" else ["avc1", "mp4v"]
        for codec in codecs:
            try:
                fourcc = cv2.VideoWriter_fourcc(*codec)
                test_writer = cv2.VideoWriter(output_video_path, fourcc, out_fps, (w, h))
                if test_writer.isOpened():
                    writer = test_writer
                    used_codec = codec
                    break
            except Exception:
                continue
        if writer is None or not writer.isOpened():
            fourcc = cv2.VideoWriter_fourcc(*"mp4v")
            writer = cv2.VideoWriter(output_video_path, fourcc, out_fps, (w, h))

        renderer = FinalVideoRenderer(freeze_seconds=freeze_last_frame_seconds)

        # Resolve measurement status (decoupled from specific types)
        status_text = "MEASURED"
        if isinstance(qc_result, bool):
            is_measured = qc_result
            status_text = "MEASURED" if is_measured else "NOT_MEASURED"
        elif isinstance(qc_result, dict):
            status_text = qc_result.get("status", "NOT_MEASURED")
            is_measured = bool(qc_result.get("is_measured", False)) or (status_text == "MEASURED")
        else:
            status_text = getattr(qc_result, "status", "NOT_MEASURED")
            is_measured = bool(getattr(qc_result, "is_measured", False)) or (status_text == "MEASURED")

        # Resolve speed value (decoupled from specific types)
        speed_kmh = None
        if release_speed is not None:
            if isinstance(release_speed, (int, float)):
                speed_kmh = float(release_speed)
            elif isinstance(release_speed, dict):
                speed_kmh = release_speed.get("speed_km_h")
            else:
                speed_kmh = getattr(release_speed, "speed_km_h", None)

        if speed_kmh is not None and speed_kmh > 0.0:
            speed_str = f"{speed_kmh:.2f} km/h"
        else:
            speed_str = "NOT MEASURED"

        if message_override:
            speed_str = message_override
            release_frame_index = 0
            show_delay_after_release_sec = 0.0

        time_str = custom_timestamp_str or datetime.datetime.now().strftime("%Y-%m-%d  %H:%M:%S")

        # Speed appears `show_delay_after_release_sec` after the release frame.
        # If no release frame is known, the badge is shown only on the closing freeze frame.
        if release_frame_index is not None and release_frame_index >= 0:
            badge_start_frame = int(release_frame_index) + int(round(out_fps * max(0.0, show_delay_after_release_sec)))
        else:
            # Release unknown: never show the speed before the ball is thrown; show it on the closing freeze only.
            badge_start_frame = 10 ** 9

        last_frame = None
        last_plain_frame = None
        frame_idx = 0
        while True:
            ret, frame = cap.read()
            if not ret or frame is None:
                break
            if frame.shape[1] != w or frame.shape[0] != h:
                frame = cv2.resize(frame, (w, h), interpolation=cv2.INTER_AREA)
            if frame_idx >= badge_start_frame:
                rendered = renderer.render_badge(
                    frame, speed_str, time_str, is_measured=is_measured, status=status_text
                )
            else:
                rendered = frame
            writer.write(rendered)
            last_frame = rendered
            last_plain_frame = frame
            frame_idx += 1

        # Freeze last frame if configured
        if last_frame is not None and freeze_last_frame_seconds > 0:
            freeze_src = last_frame
            # If the video ended before the speed was due to appear, still show it on the freeze
            if frame_idx <= badge_start_frame and last_plain_frame is not None:
                freeze_src = renderer.render_badge(
                    last_plain_frame, speed_str, time_str, is_measured=is_measured, status=status_text
                )
            freeze_frames = int(round(out_fps * freeze_last_frame_seconds))
            for _ in range(freeze_frames):
                writer.write(freeze_src)
    finally:
        cap.release()
        if writer is not None:
            writer.release()

    if used_codec != "avc1":
        _convert_to_h264(output_video_path)
    return output_video_path


def _convert_to_h264(path: str) -> None:
    """
    OpenCV on the Linux server cannot write H.264, and many browsers and phones cannot play what it writes
    instead. ffmpeg converts it. If that is not possible the video stays as it is.
    """
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return
    converted = f"{path}.h264.mp4"
    try:
        subprocess.run(
            [ffmpeg, "-loglevel", "error", "-y", "-i", path, "-c:v", "libx264", "-preset", "veryfast",
             "-crf", "20", "-pix_fmt", "yuv420p", "-movflags", "+faststart", converted],
            check=True, capture_output=True, timeout=600)
        os.replace(converted, path)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"Could not convert the video to H.264: {exc}", file=sys.stderr)
        if os.path.isfile(converted):
            os.remove(converted)