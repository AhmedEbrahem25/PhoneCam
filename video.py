"""Frame composition and the virtual camera loop.

Frames arrive either as PyAV frames (WebRTC) or as JPEG bytes (fallback transport). Scaling and
colour conversion go through FFmpeg's swscale via PyAV, so OpenCV is not needed.
"""
from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Callable

import av
import numpy as np
import simplejpeg

FIT_MODES = ("blur", "fit", "fill")


def _scale(frame: av.VideoFrame, w: int, h: int) -> np.ndarray:
    w, h = max(2, int(w)), max(2, int(h))
    shrink = w * h < frame.width * frame.height
    return frame.reformat(width=w, height=h, format="bgr24",
                          interpolation="AREA" if shrink else "BILINEAR").to_ndarray()


def jpeg_to_frame(data: bytes) -> av.VideoFrame | None:
    try:
        return av.VideoFrame.from_ndarray(simplejpeg.decode_jpeg(data, colorspace="BGR"), format="bgr24")
    except Exception:
        return None


def _backdrop(frame: av.VideoFrame, W: int, H: int) -> np.ndarray:
    """Blurred, darkened cover-crop of the frame: shrink a lot, soften, scale back up."""
    sw, sh = max(W // 32, 4), max(H // 32, 4)
    s = max(sw / frame.width, sh / frame.height)
    nw, nh = max(sw, round(frame.width * s)), max(sh, round(frame.height * s))
    small = _scale(frame, nw, nh)
    y, x = (nh - sh) // 2, (nw - sw) // 2
    small = small[y:y + sh, x:x + sw].astype(np.float32)
    for _ in range(2):  # 3x3 box blur, twice
        p = np.pad(small, ((1, 1), (1, 1), (0, 0)), mode="edge")
        small = sum(p[dy:dy + sh, dx:dx + sw] for dy in range(3) for dx in range(3)) / 9
    small = np.ascontiguousarray((small * 0.5).astype(np.uint8))
    up = av.VideoFrame.from_ndarray(small, format="bgr24")
    return np.array(_scale(up, W, H))  # writable copy


def compose(frame: av.VideoFrame, W: int, H: int, fit: str, mirror: bool = False) -> np.ndarray:
    """Place a phone frame of any size/orientation into the fixed W x H output."""
    w, h = frame.width, frame.height
    if fit == "fill":
        s = max(W / w, H / h)
        nw, nh = max(W, round(w * s)), max(H, round(h * s))
        img = _scale(frame, nw, nh)
        y, x = (nh - H) // 2, (nw - W) // 2
        out = img[y:y + H, x:x + W]
    else:
        s = min(W / w, H / h)
        fw, fh = min(W, round(w * s)), min(H, round(h * s))
        fg = _scale(frame, fw, fh)
        if (fw, fh) == (W, H):
            out = fg
        else:
            out = _backdrop(frame, W, H) if fit == "blur" else np.zeros((H, W, 3), np.uint8)
            y, x = (H - fh) // 2, (W - fw) // 2
            out[y:y + fh, x:x + fw] = fg
    if mirror:
        out = out[:, ::-1]
    return np.ascontiguousarray(out)


def load_placeholder(path: Path, W: int, H: int) -> np.ndarray:
    try:
        frame = jpeg_to_frame(path.read_bytes())
    except OSError:
        frame = None
    if frame is None:
        return np.full((H, W, 3), 20, np.uint8)
    return compose(frame, W, H, "fill")


class VirtualCamera(threading.Thread):
    """Feeds the virtual camera at a steady rate and hands JPEG previews to the control panel.

    The loop keeps running (for the preview) even when the camera driver is missing; it retries
    opening the camera every few seconds.
    """

    def __init__(self, cfg: dict, status: dict, get_source: Callable, get_mirror: Callable[[], bool],
                 on_preview: Callable[[bytes], None], wants_preview: Callable[[], bool],
                 placeholder: Path, stop: threading.Event):
        super().__init__(daemon=True, name="vcam")
        self.cfg, self.status = cfg, status
        self.get_source, self.get_mirror = get_source, get_mirror
        self.on_preview, self.wants_preview = on_preview, wants_preview
        self.placeholder, self.stop_event = placeholder, stop

    def _open(self):
        try:
            import pyvirtualcam
            from pyvirtualcam import PixelFormat
        except Exception as e:
            self.status.update(state="error", detail=f"pyvirtualcam unavailable: {e}", device="")
            return None
        try:
            cam = pyvirtualcam.Camera(self.cfg["width"], self.cfg["height"], self.cfg["fps"],
                                      fmt=PixelFormat.BGR, backend=self.cfg.get("backend"))
        except Exception as e:
            self.status.update(state="error", detail=str(e), device="")
            return None
        self.status.update(state="on", detail="", device=cam.device)
        return cam

    def run(self) -> None:
        W, H, FPS = self.cfg["width"], self.cfg["height"], self.cfg["fps"]
        idle = load_placeholder(self.placeholder, W, H)
        step = max(1, W // 640)  # preview at ~640 px wide
        cam, retry_at = None, 0.0
        out, key = idle, None
        last_preview, period = 0.0, 1 / FPS
        due = time.perf_counter()
        while not self.stop_event.is_set():
            now = time.monotonic()
            if cam is None and now >= retry_at:
                cam = self._open()
                retry_at = now + 5

            src = self.get_source()  # (seq, frame) or None
            if src is None:
                out, key = idle, None
            else:
                k = (src[0], self.cfg["fit"], self.get_mirror())
                if k != key:
                    try:
                        out = compose(src[1], W, H, self.cfg["fit"], k[2])
                    except Exception as e:  # a bad frame must not kill the camera
                        print(f"[vcam] frame skipped: {e}")
                    key = k

            if cam is not None:
                try:
                    cam.send(out)
                except Exception as e:
                    self.status.update(state="error", detail=str(e), device="")
                    cam.close()
                    cam, retry_at = None, now + 5

            if now - last_preview >= 1 / 12 and self.wants_preview():
                last_preview = now
                try:
                    self.on_preview(simplejpeg.encode_jpeg(np.ascontiguousarray(out[::step, ::step]),
                                                           quality=75, colorspace="BGR"))
                except Exception:
                    pass

            due += period
            delay = due - time.perf_counter()
            if delay > 0:
                time.sleep(delay)
            else:
                due = time.perf_counter()
        if cam is not None:
            cam.close()
