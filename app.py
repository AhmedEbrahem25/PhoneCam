"""PhoneCam: use your phone as a PC webcam and microphone over Wi-Fi or USB, with no app on the phone.

The phone opens a web page (scanned from a QR code). Camera and mic go over WebRTC (H.264 /
Opus), falling back to JPEG frames and PCM over the WebSocket when WebRTC can't connect.
This process feeds a virtual camera (OBS Virtual Camera driver via pyvirtualcam) and a
virtual audio cable, so Zoom / Meet / Teams / Discord / OBS see a normal webcam and mic.
The control panel lives in its own window with a tray icon.
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import ipaddress
import json
import os
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path

import av
import numpy as np
import qrcode
import qrcode.image.svg
from aiohttp import WSMsgType, web
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

import desktop
from audio import VBCABLE_URL, AudioSink
from rtc import RtcSession
from video import FIT_MODES, VirtualCamera, jpeg_to_frame
from winaudio import DefaultMic

ROOT = Path(__file__).resolve().parent
BUNDLE = Path(getattr(sys, "_MEIPASS", ROOT))  # PyInstaller unpacks data files here
STATIC = BUNDLE / "static"
ICON = BUNDLE / "assets" / "icon.ico"
PLACEHOLDER = BUNDLE / "assets" / "placeholder.jpg"
DATA = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "PhoneCam"
CONFIG_FILE = DATA / "config.json"
CERT_FILE = DATA / "cert.pem"
KEY_FILE = DATA / "key.pem"

DEFAULTS = {
    "token": None,
    "https_port": 8443,
    "local_port": 8080,
    "width": 1280,
    "height": 720,
    "fps": 30,
    "fit": "blur",
    "backend": None,
    "audio_device": None,
    "auto_default_mic": True,
    "mic_previous": None,
}
PHONE_COMMANDS = ("switch", "torch", "zoom", "quality", "mirror", "mic")
VIDEO, AUDIO = 1, 2  # first byte of each binary message from the phone (fallback transport)
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


# ---------------------------------------------------------------- config / network

def load_config() -> dict:
    cfg = dict(DEFAULTS)
    try:
        cfg.update(json.loads(CONFIG_FILE.read_text("utf-8")))
    except (OSError, ValueError):
        pass
    if not cfg["token"]:
        cfg["token"] = secrets.token_urlsafe(6)
    return cfg


def save_config(cfg: dict) -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    CONFIG_FILE.write_text(json.dumps(cfg, indent=2), "utf-8")


def lan_ips() -> list[str]:
    """LAN IPv4 addresses, the one used for the default route first."""
    found = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))  # no packet is sent
            found.append(s.getsockname()[0])
    except OSError:
        pass
    try:
        found += [i[4][0] for i in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)]
    except OSError:
        pass
    out = []
    for ip in found:
        addr = ipaddress.ip_address(ip)
        if not (addr.is_loopback or addr.is_link_local) and ip not in out:
            out.append(ip)
    return out


def ensure_cert(ips: list[str]) -> None:
    """Self-signed certificate: phone browsers only allow camera access on HTTPS."""
    now = dt.datetime.now(dt.timezone.utc)
    if CERT_FILE.exists() and KEY_FILE.exists():
        try:
            cert = x509.load_pem_x509_certificate(CERT_FILE.read_bytes())
            san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
            have = {str(a) for a in san.get_values_for_type(x509.IPAddress)}
            if set(ips) <= have and cert.not_valid_after_utc > now + dt.timedelta(days=7):
                return
        except Exception:
            pass
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "PhoneCam")])
    alt = [x509.DNSName("localhost")] + [x509.IPAddress(ipaddress.ip_address(ip)) for ip in ips]
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=397))
        .add_extension(x509.SubjectAlternativeName(alt), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(key, hashes.SHA256())
    )
    DATA.mkdir(parents=True, exist_ok=True)
    KEY_FILE.write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    CERT_FILE.write_bytes(cert.public_bytes(serialization.Encoding.PEM))


def find_adb() -> str | None:
    adb = shutil.which("adb")
    if adb:
        return adb
    sdk = Path(os.environ.get("LOCALAPPDATA", "")) / "Android" / "Sdk" / "platform-tools" / "adb.exe"
    return str(sdk) if sdk.exists() else None


# ---------------------------------------------------------------- shared state

class Hub:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.loop: asyncio.AbstractEventLoop | None = None
        self.ips: list[str] = []
        self.adb = find_adb()
        self.audio = AudioSink(cfg.get("audio_device"))
        self.default_mic = DefaultMic(cfg, save_config)
        self.shell: desktop.Shell | None = None
        # Latest phone frame, read by the vcam thread: (seq, av.VideoFrame or JPEG bytes).
        self.source: tuple[int, av.VideoFrame | bytes] | None = None
        self._decoded: tuple[int, av.VideoFrame] | None = None
        self.seq = 0
        self.phone_ws: web.WebSocketResponse | None = None
        self.phone_info: dict = {}
        self.phone_state: dict = {}
        self.phone_stats: dict = {}
        self.transport: str | None = None  # "webrtc" | "jpeg"
        self.rtc = RtcSession(self.on_rtc_video, self.on_rtc_audio, self.on_rtc_state)
        self.dashboards: dict[web.WebSocketResponse, dict] = {}
        self.vcam = {"state": "starting", "detail": "", "device": ""}
        self._rx_frames = self._rx_bytes = 0
        self.rx_fps = self.rx_kbps = 0.0

    def urls(self) -> list[str]:
        port, k = self.cfg["https_port"], self.cfg["token"]
        return [f"https://{ip}:{port}/?k={k}" for ip in self.ips]

    def status(self) -> dict:
        phone = None
        if self.phone_ws is not None:
            webrtc = self.transport == "webrtc"
            kbps = self.phone_stats.get("kbps", 0) if webrtc else self.rx_kbps
            phone = {**self.phone_info, "state": self.phone_state, "stats": self.phone_stats,
                     "transport": self.transport, "codec": self.rtc.codec if webrtc else "JPEG",
                     "rx_fps": round(self.rx_fps, 1), "rx_kbps": round(kbps or 0)}
        return {
            "type": "status",
            "urls": self.urls(),
            "usb": bool(self.adb),
            "fit": self.cfg["fit"],
            "vcam": {**self.vcam, "width": self.cfg["width"], "height": self.cfg["height"], "fps": self.cfg["fps"]},
            "phone": phone,
            "audio": self.audio.status(),
            "default_mic": self.default_mic.status(),
            "autostart": desktop.autostart_enabled(),
            "desktop": self.shell is not None,
        }

    # frames (vcam thread side) ----------------------------------------------
    def current_frame(self) -> tuple[int, av.VideoFrame] | None:
        src = self.source
        if self.phone_ws is None or src is None:
            return None
        if isinstance(src[1], bytes):  # fallback transport: decode lazily, once per frame
            if self._decoded is None or self._decoded[0] != src[0]:
                frame = jpeg_to_frame(src[1])
                if frame is None:
                    return self._decoded
                self._decoded = (src[0], frame)
            return self._decoded
        return src  # type: ignore[return-value]

    def mirror(self) -> bool:
        return bool(self.phone_state.get("mirror"))

    def wants_preview(self) -> bool:
        return any(st["visible"] for st in self.dashboards.values())

    def on_preview(self, jpeg: bytes) -> None:  # called from the vcam thread
        if self.loop is not None:
            self.loop.call_soon_threadsafe(self._fan_out_preview, jpeg)

    def _fan_out_preview(self, jpeg: bytes) -> None:
        for ws, st in list(self.dashboards.items()):
            if st["visible"] and not st["busy"]:
                st["busy"] = True
                asyncio.create_task(self._send_preview(ws, st, jpeg))

    @staticmethod
    async def _send_preview(ws, st, data):
        try:
            await ws.send_bytes(data)
        except Exception:
            pass
        finally:
            st["busy"] = False

    # input from the phone -----------------------------------------------------
    def on_rtc_video(self, frame: av.VideoFrame) -> None:
        self.seq += 1
        self.source = (self.seq, frame)
        self._rx_frames += 1

    def on_rtc_audio(self, mono: np.ndarray, rate: int) -> None:
        self.audio.push_array(mono, rate)

    def on_rtc_state(self, state: str) -> None:
        print(f"[webrtc] {state} at {time.strftime('%H:%M:%S')}")
        if state == "connected":
            self.transport = "webrtc"
        elif state in ("failed", "closed") and self.transport == "webrtc":
            self.transport = None
        asyncio.create_task(self.broadcast(self.status()))

    def push_binary(self, data: bytes) -> None:
        if len(data) < 2:
            return
        if data[0] == VIDEO:
            if self.transport != "webrtc":
                self.transport = "jpeg"
            self.seq += 1
            self.source = (self.seq, data[1:])
            self._rx_frames += 1
            self._rx_bytes += len(data)
        elif data[0] == AUDIO and len(data) > 5:
            self.audio.push(data[5:], int.from_bytes(data[1:5], "little"))

    async def phone_message(self, m: dict) -> None:
        kind = m.pop("type", None)
        if kind == "hello":
            self.phone_info["name"] = str(m.get("name") or "Phone")[:60]
        elif kind == "state":
            self.phone_state = m
            await self.broadcast(self.status())
        elif kind == "stats":
            self.phone_stats = m
        elif kind == "rtc-offer":
            try:
                t0 = time.perf_counter()
                answer = await self.rtc.accept(str(m.get("sdp", "")))
                print(f"[webrtc] answered in {(time.perf_counter() - t0) * 1000:.0f} ms ({self.rtc.codec})")
                await self.to_phone({"cmd": "rtc-answer", "sdp": answer})
            except Exception as e:
                print(f"[webrtc] offer rejected: {e}")
                await self.rtc.close()
                await self.to_phone({"cmd": "rtc-failed", "reason": str(e)})
        elif kind == "transport" and m.get("value") == "jpeg":
            await self.rtc.close()
            self.transport = "jpeg"
            await self.broadcast(self.status())

    async def phone_gone(self) -> None:
        await self.rtc.close()
        self.phone_ws, self.source, self._decoded, self.transport = None, None, None, None
        await self.broadcast(self.status())

    # messaging ------------------------------------------------------------
    async def broadcast(self, obj: dict) -> None:
        msg = json.dumps(obj)
        await asyncio.gather(*(ws.send_str(msg) for ws in list(self.dashboards)), return_exceptions=True)

    async def to_phone(self, obj: dict) -> None:
        if self.phone_ws is not None:
            try:
                await self.phone_ws.send_json(obj)
            except Exception:
                pass

    async def ticker(self) -> None:
        last, n = time.monotonic(), 0
        while True:
            await asyncio.sleep(1)
            now = time.monotonic()
            span = max(now - last, 1e-3)
            self.rx_fps = self._rx_frames / span
            self.rx_kbps = self._rx_bytes * 8 / 1000 / span
            self._rx_frames = self._rx_bytes = 0
            last = now
            n += 1
            if n % 10 == 0:
                self.ips = lan_ips() or self.ips
            if self.dashboards:
                await self.broadcast(await asyncio.to_thread(self.status))

    async def level_ticker(self) -> None:
        """Mic level for the meter in the control panel, faster than the status tick."""
        while True:
            await asyncio.sleep(0.08)
            if self.dashboards and self.phone_ws is not None:
                live = time.monotonic() - self.audio.last_audio < 1.0
                self.audio.level *= 0.85
                await self.broadcast({"type": "level", "v": round(min(self.audio.level, 1.0), 3) if live else 0})

    async def handle_dashboard(self, m: dict, ws) -> None:
        cmd, value = m.get("cmd"), m.get("value")
        if cmd == "visible":
            if ws in self.dashboards:
                self.dashboards[ws]["visible"] = bool(value)
            return
        if cmd == "fit" and value in FIT_MODES:
            self.cfg["fit"] = value
            save_config(self.cfg)
        elif cmd == "audio_device":
            self.cfg["audio_device"] = value or None
            save_config(self.cfg)
            await asyncio.to_thread(self.audio.set_device, value or None)
        elif cmd == "audio_rescan":
            await asyncio.to_thread(self.audio.rescan)
            await asyncio.to_thread(self.default_mic.claim)
        elif cmd == "auto_default_mic":
            self.cfg["auto_default_mic"] = bool(value)
            save_config(self.cfg)
            await asyncio.to_thread(self.default_mic.claim if value else self.default_mic.release)
        elif cmd == "autostart":
            await asyncio.to_thread(desktop.set_autostart, bool(value))
        elif cmd == "quit" and self.shell is not None:
            self.shell.quit()
            return
        elif cmd == "open_vbcable":
            webbrowser.open(VBCABLE_URL)
            return
        elif cmd == "usb":
            ok, msg = await asyncio.to_thread(self.usb_connect)
            await ws.send_json({"type": "toast", "ok": ok, "msg": msg})
            return
        elif cmd in PHONE_COMMANDS:
            await self.to_phone(m)
            return
        else:
            return
        await self.broadcast(await asyncio.to_thread(self.status))

    def usb_connect(self) -> tuple[bool, str]:
        if not self.adb:
            return False, "adb not found"
        port = self.cfg["local_port"]
        url = f"http://localhost:{port}/phone?k={self.cfg['token']}"
        run = lambda *a: subprocess.run([self.adb, *a], capture_output=True, text=True,
                                        timeout=15, creationflags=NO_WINDOW)
        try:
            r = run("reverse", f"tcp:{port}", f"tcp:{port}")
            if r.returncode != 0:
                return False, (r.stderr or r.stdout).strip() or "adb reverse failed"
            run("shell", f"am start -a android.intent.action.VIEW -d '{url}'")
        except (OSError, subprocess.TimeoutExpired) as e:
            return False, str(e)
        return True, url


# ---------------------------------------------------------------- web handlers

def make_apps(hub: Hub) -> tuple[web.Application, web.Application]:
    def page(name):
        async def handler(_request):
            return web.FileResponse(STATIC / name, headers={"Cache-Control": "no-store"})
        return handler

    async def ws_phone(request: web.Request):
        ws = web.WebSocketResponse(max_msg_size=16 * 1024 * 1024, heartbeat=10)
        await ws.prepare(request)
        if request.query.get("k") != hub.cfg["token"]:
            await ws.close(code=4003, message=b"bad key")
            return ws
        old = hub.phone_ws
        if old is not None:
            await hub.rtc.close()
            hub.phone_ws = None
            await old.close(code=4000, message=b"replaced")
        hub.phone_ws, hub.transport = ws, None
        hub.phone_info = {"name": "Phone", "addr": request.remote,
                          "link": "wifi" if request.secure else "usb"}
        hub.phone_state, hub.phone_stats = {}, {}
        print(f"[phone] connected from {request.remote}")
        await hub.to_phone({"cmd": "hello", "fit": hub.cfg["fit"]})
        try:
            async for msg in ws:
                if msg.type == WSMsgType.BINARY:
                    hub.push_binary(msg.data)
                elif msg.type == WSMsgType.TEXT:
                    try:
                        m = json.loads(msg.data)
                    except ValueError:
                        continue
                    if isinstance(m, dict):
                        await hub.phone_message(m)
        finally:
            if hub.phone_ws is ws:
                print("[phone] disconnected")
                await hub.phone_gone()
        return ws

    def from_panel(request: web.Request, allow_missing: bool = False) -> bool:
        # WebSockets ignore CORS, so any web page could reach 127.0.0.1. Only our own panel
        # (or a non-browser caller with no Origin, such as a second PhoneCam launch) gets in.
        origin = request.headers.get("Origin")
        if origin is None:
            return allow_missing
        port = hub.cfg["local_port"]
        return origin in (f"http://127.0.0.1:{port}", f"http://localhost:{port}")

    async def ws_dash(request: web.Request):
        if not from_panel(request):
            raise web.HTTPForbidden()
        ws = web.WebSocketResponse(heartbeat=20)
        await ws.prepare(request)
        hub.dashboards[ws] = {"busy": False, "visible": True}
        await ws.send_json(await asyncio.to_thread(hub.status))
        try:
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    try:
                        await hub.handle_dashboard(json.loads(msg.data), ws)
                    except ValueError:
                        pass
        finally:
            hub.dashboards.pop(ws, None)
        return ws

    async def show_window(request: web.Request):
        if not from_panel(request, allow_missing=True):
            raise web.HTTPForbidden()
        if hub.shell is not None:
            hub.shell.show()
        return web.Response(text="ok")

    async def qr_svg(request: web.Request):
        urls = hub.urls()
        try:
            url = urls[int(request.query.get("i", 0))]
        except (ValueError, IndexError):
            raise web.HTTPNotFound()
        img = qrcode.make(url, image_factory=qrcode.image.svg.SvgPathFillImage, box_size=10, border=2)
        return web.Response(body=img.to_string(), content_type="image/svg+xml",
                            headers={"Cache-Control": "no-store"})

    local = web.Application()
    local.add_routes([
        web.get("/", page("dashboard.html")),
        web.get("/phone", page("phone.html")),
        web.get("/ws/phone", ws_phone),
        web.get("/ws/dash", ws_dash),
        web.get("/qr.svg", qr_svg),
        web.post("/api/show", show_window),  # a second launch asks us to come to the front
    ])
    lan = web.Application()
    lan.add_routes([web.get("/", page("phone.html")), web.get("/ws/phone", ws_phone)])
    return local, lan


async def start_site(app, host, port, ssl_ctx=None, tries=10) -> tuple[web.AppRunner, int]:
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    for p in range(port, port + tries):
        try:
            await web.TCPSite(runner, host, p, ssl_context=ssl_ctx).start()
            return runner, p
        except OSError:
            continue
    raise SystemExit(f"No free port in {port}-{port + tries - 1}")


async def serve(args, stop: threading.Event, ready: threading.Event, box: dict) -> None:
    try:
        cfg = load_config()
        if args.size:
            cfg["width"], cfg["height"] = map(int, args.size.lower().split("x"))
        if args.fps:
            cfg["fps"] = args.fps
        if args.backend:
            cfg["backend"] = args.backend

        hub = Hub(cfg)
        hub.loop = asyncio.get_running_loop()
        hub.ips = lan_ips()
        ensure_cert(hub.ips)
        ssl_ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        ssl_ctx.load_cert_chain(CERT_FILE, KEY_FILE)

        local_app, lan_app = make_apps(hub)
        _, cfg["local_port"] = await start_site(local_app, "127.0.0.1", cfg["local_port"])
        _, cfg["https_port"] = await start_site(lan_app, "0.0.0.0", cfg["https_port"], ssl_ctx)
        save_config(cfg)
        await asyncio.to_thread(hub.audio.open)
        await asyncio.to_thread(hub.default_mic.claim)
    except BaseException as e:  # SystemExit from start_site included
        box["error"] = str(e) or type(e).__name__
        ready.set()
        return

    VirtualCamera(cfg, hub.vcam, hub.current_frame, hub.mirror, hub.on_preview, hub.wants_preview,
                  PLACEHOLDER, stop).start()
    asyncio.create_task(hub.ticker())
    asyncio.create_task(hub.level_ticker())

    box["hub"], box["url"] = hub, f"http://127.0.0.1:{cfg['local_port']}/"
    print("\n  PhoneCam is running")
    print(f"  Control panel : {box['url']}")
    for u in hub.urls():
        print(f"  Phone link    : {u}")
    print(f"  Camera        : {cfg['width']}x{cfg['height']} @ {cfg['fps']} fps -> OBS Virtual Camera")
    print(f"  Microphone    : {hub.audio.device_name or 'no virtual audio cable found'}\n")
    ready.set()
    await asyncio.Event().wait()


def run_server(args, stop: threading.Event) -> tuple[str, Hub]:
    """Run the web server and virtual devices on background threads; return the panel URL."""
    ready, box = threading.Event(), {}
    threading.Thread(target=lambda: asyncio.run(serve(args, stop, ready, box)), daemon=True, name="server").start()
    if not ready.wait(30):
        raise RuntimeError("The server did not start in time.")
    if "error" in box:
        raise RuntimeError(box["error"])
    return box["url"], box["hub"]


def wait_forever(stop: threading.Event) -> None:
    while not stop.wait(0.5):
        pass


def main() -> int:
    ap = argparse.ArgumentParser(description="Use your phone as a PC webcam and microphone.")
    ap.add_argument("--size", help="virtual camera size, e.g. 1920x1080 (default 1280x720)")
    ap.add_argument("--fps", type=int, help="virtual camera frame rate (default 30)")
    ap.add_argument("--backend", help="pyvirtualcam backend: obs or unitycapture")
    ap.add_argument("--minimized", action="store_true", help="start in the tray (used by autostart)")
    ap.add_argument("--browser", action="store_true", help="open the control panel in the browser instead of a window")
    ap.add_argument("--headless", action="store_true", help="no control panel at all")
    args = ap.parse_args()

    if getattr(sys, "frozen", False):  # windowed exe: no console, keep a log instead
        DATA.mkdir(parents=True, exist_ok=True)
        sys.stdout = sys.stderr = open(DATA / "phonecam.log", "w", encoding="utf-8", buffering=1)
    if desktop.already_running(f"http://127.0.0.1:{load_config()['local_port']}/api/show"):
        return 0

    stop = threading.Event()
    try:
        url, hub = run_server(args, stop)
    except Exception as e:
        desktop.message_box(f"PhoneCam could not start:\n\n{e}", error=True)
        return 1
    try:
        if args.headless:
            wait_forever(stop)
        else:
            shell = desktop.Shell(url, ICON, start_hidden=args.minimized)
            hub.shell = shell
            if args.browser or not shell.run():
                hub.shell = None
                webbrowser.open(url)
                print("  Press Ctrl+C to quit.")
                wait_forever(stop)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        hub.default_mic.release()
        hub.audio.close()
        time.sleep(0.3)  # let the camera thread release the device
    return 0


if __name__ == "__main__":
    sys.exit(main())
