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
import os
import sys
import cv2
import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFont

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
        Overlays the same speed badge the website shows on its player, with the date and time on top:
          date and time / BOWLING SPEED / <speed> KM/H / MEASURED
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
    """The badge as an RGBA picture. Sizes are the website's CSS pixels (style.css .live-badge-*)."""
    k = max(1.0, 2.4 * max(frame_w, frame_h) / 1920.0)     # video pixels per CSS pixel
    u = k * 2                                               # drawn twice as large, then shrunk (smooth edges)

    def font(name: str, size: float, weight: Optional[str] = None) -> ImageFont.FreeTypeFont:
        f = ImageFont.truetype(os.path.join(FONT_DIR, name), max(1, int(round(size * u))))
        if weight:
            f.set_variation_by_name(weight)
        return f

    has_speed = speed_text.endswith(" km/h")
    big = font("BebasNeue-Regular.ttf", 28 if has_speed else 20)
    bold = int(round(0.3 * u))                              # the page draws this font bold

    # each line: (height, [(text, font, colour, letter spacing, stroke)])
    lines = [(15, [(timestamp_str, font("Inter.ttf", 10, "SemiBold"), "#cbd5e1", 0, 0)]),
             (14, [("BOWLING SPEED", font("Inter.ttf", 10, "Bold"), "#94a3b8", 1, 0)])]
    if has_speed:
        lines.append((31, [(speed_text[:-5], big, "#ffffff", 0, bold),
                           (" KM/H", font("BebasNeue-Regular.ttf", 13), "#38bdf8", 0, bold // 2)]))
    else:
        lines.append((31, [(speed_text, big, "#ffffff", 0, bold)]))
    if is_measured:
        lines.append((16, [("MEASURED", font("Inter.ttf", 10, "Bold"), "#22c55e", 0.5, 0)]))

    def width(text, f, spacing, stroke):
        return f.getlength(text) + spacing * u * max(0, len(text) - 1) + 2 * stroke

    text_w = max(sum(width(t, f, sp, st) for t, f, _c, sp, st in parts) for _h, parts in lines)
    pw = int(round(text_w + (5 + 16 + 16) * u))
    ph = int(round((sum(line_h for line_h, _p in lines) + 8 + 8) * u))

    box = Image.new("RGBA", (pw, ph), (15, 23, 42, 224))
    draw = ImageDraw.Draw(box)
    draw.rectangle((0, 0, int(round(5 * u)) - 1, ph), fill="#22c55e")
    shape = Image.new("L", (pw, ph), 0)
    ImageDraw.Draw(shape).rounded_rectangle((0, 0, pw - 1, ph - 1), radius=int(round(8 * u)), fill=255)
    draw.rounded_rectangle((0, 0, pw - 1, ph - 1), radius=int(round(8 * u)),
                           outline=(70, 77, 92, 255), width=max(1, int(round(u))))
    draw.rectangle((0, int(8 * u), int(round(5 * u)) - 1, ph - int(8 * u)), fill="#22c55e")

    y = 8 * u
    for line_h, parts in lines:
        x = (5 + 16) * u
        baseline = y + line_h * u * (0.82 if line_h > 20 else 0.75)
        for text, f, colour, spacing, stroke in parts:
            for piece in (text if spacing else [text]):
                draw.text((x, baseline), piece, font=f, fill=colour, anchor="ls",
                          stroke_width=stroke, stroke_fill=colour)
                x += f.getlength(piece) + spacing * u
        y += line_h * u

    box.putalpha(ImageChops.multiply(box.getchannel("A"), shape))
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

        codecs = ["mp4v"] if sys.platform == "win32" else ["avc1", "mp4v"]
        for codec in codecs:
            try:
                fourcc = cv2.VideoWriter_fourcc(*codec)
                test_writer = cv2.VideoWriter(output_video_path, fourcc, out_fps, (w, h))
                if test_writer.isOpened():
                    writer = test_writer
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

    return output_video_path