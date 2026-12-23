"""Desktop shell: native window for the control panel, tray icon, single instance, autostart."""
from __future__ import annotations

import os
import sys
import threading
from pathlib import Path

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
APP_NAME = "PhoneCam"


# ---------------------------------------------------------------- small Windows helpers

def message_box(text: str, error: bool = False) -> None:
    if os.name == "nt":
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, APP_NAME, 0x10 if error else 0x40)
    else:
        print(text)


def already_running(show_url: str | None = None) -> bool:
    """Single instance: two copies would fight over the virtual camera.

    If a copy is already running, ask it (over its local control-panel port) to show its window.
    """
    if os.name != "nt":
        return False
    import ctypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW(None, False, "Local\\PhoneCamSingleInstance")  # handle lives until exit
    if ctypes.get_last_error() != 183:  # ERROR_ALREADY_EXISTS
        return False
    if show_url:
        import urllib.request
        try:
            urllib.request.urlopen(show_url, data=b"", timeout=3).close()
            return True
        except OSError:
            pass
    message_box("PhoneCam is already running (look for its icon next to the clock).")
    return True


def launch_command() -> str:
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" --minimized'
    pyw = Path(sys.executable).with_name("pythonw.exe")
    return f'"{pyw if pyw.exists() else sys.executable}" "{Path(__file__).with_name("app.py")}" --minimized'


def autostart_enabled() -> bool:
    if os.name != "nt":
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, APP_NAME)
            return True
    except OSError:
        return False


def set_autostart(on: bool) -> None:
    if os.name != "nt":
        return
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if on:
            winreg.SetValueEx(k, APP_NAME, 0, winreg.REG_SZ, launch_command())
        else:
            try:
                winreg.DeleteValue(k, APP_NAME)
            except FileNotFoundError:
                pass


# ---------------------------------------------------------------- window + tray

class Shell:
    """Window that hides to the tray on close; Quit from the tray (or the panel) ends the app."""

    def __init__(self, url: str, icon_path: Path, start_hidden: bool):
        self.url, self.icon_path, self.start_hidden = url, icon_path, start_hidden
        self.window = None
        self.tray = None
        self.quitting = False
        self._told_about_tray = False

    def run(self) -> bool:
        """Blocks until the app quits. False if no native window could be shown."""
        try:
            import webview
        except Exception as e:
            print(f"[window] pywebview unavailable ({e})")
            return False
        self._start_tray()
        self.window = webview.create_window(
            APP_NAME, self.url, width=1220, height=820, min_size=(860, 620),
            background_color="#0d0f12", text_select=True, hidden=self.start_hidden)
        if self.tray is not None:
            self.window.events.closing += self._on_closing
        try:
            webview.start(icon=str(self.icon_path) if self.icon_path.exists() else None)
        except Exception as e:
            print(f"[window] could not open ({e})")
            self._stop_tray()
            return False
        self._stop_tray()
        return True

    def _on_closing(self):
        if self.quitting:
            return True
        self.window.hide()  # keep running in the tray
        if not self._told_about_tray and self.tray is not None:
            self._told_about_tray = True
            try:
                self.tray.notify("PhoneCam is still running. Right-click the tray icon to quit.", APP_NAME)
            except Exception:
                pass
        return False

    def show(self) -> None:
        if self.window is not None:
            self.window.show()
            self.window.restore()

    def quit(self) -> None:
        self.quitting = True
        if self.window is not None:
            self.window.destroy()

    def _start_tray(self) -> None:
        try:
            import pystray
            from PIL import Image
        except Exception as e:
            print(f"[tray] unavailable ({e}); closing the window will quit")
            return
        png = self.icon_path.with_suffix(".png")
        image = Image.open(png if png.exists() else self.icon_path)
        menu = pystray.Menu(
            pystray.MenuItem("Open PhoneCam", lambda: self.show(), default=True),
            pystray.MenuItem("Start with Windows", lambda: set_autostart(not autostart_enabled()),
                             checked=lambda _item: autostart_enabled()),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit", lambda: self.quit()),
        )
        self.tray = pystray.Icon(APP_NAME, image, APP_NAME, menu)
        threading.Thread(target=self.tray.run, daemon=True, name="tray").start()

    def _stop_tray(self) -> None:
        if self.tray is not None:
            try:
                self.tray.stop()
            except Exception:
                pass
