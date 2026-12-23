"""Switch Windows' default microphone to the virtual cable while PhoneCam runs, and back after.

Uses the Core Audio IMMDeviceEnumerator and the undocumented-but-stable IPolicyConfig through
raw ctypes vtable calls, so no extra packages are needed.
"""
from __future__ import annotations

import ctypes
import sys
import uuid

E_CAPTURE, ROLES = 1, (0, 1, 2)  # eCapture; eConsole, eMultimedia, eCommunications
CLSID_MMDeviceEnumerator = "BCDE0395-E52F-467C-8E3D-C4579291692E"
IID_IMMDeviceEnumerator = "A95664D2-9614-4F35-A746-DE8DB63617E6"
CLSID_PolicyConfigClient = "870AF99C-171D-4F9E-AF0D-E63DF40C2BC9"
IID_IPolicyConfig = "F8679F50-850A-41CF-9C72-430F290290C8"
CAPTURE_KEY = r"SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\Capture"
PKEY_DESCRIPTION = "{a45c254e-df1c-4efd-8020-67d146a850e0},2"  # e.g. "CABLE Output"
PKEY_INTERFACE = "{b3f8fa53-0004-438e-9003-51a46e139bfc},6"    # e.g. "VB-Audio Virtual Cable"
CABLE_HINTS = ("CABLE Output", "VoiceMeeter Output", "VoiceMeeter Aux Output")


class _GUID(ctypes.Structure):
    _fields_ = [("d1", ctypes.c_ulong), ("d2", ctypes.c_ushort), ("d3", ctypes.c_ushort), ("d4", ctypes.c_ubyte * 8)]


def _guid(s: str) -> _GUID:
    return _GUID.from_buffer_copy(uuid.UUID(s).bytes_le)


def _create(clsid: str, iid: str) -> ctypes.c_void_p:
    ole32 = ctypes.OleDLL("ole32")
    ole32.CoInitializeEx(None, 0)
    p = ctypes.c_void_p()
    ole32.CoCreateInstance(ctypes.byref(_guid(clsid)), None, 23, ctypes.byref(_guid(iid)), ctypes.byref(p))
    return p


def _call(obj, index: int, *args, argtypes=()):
    vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    fn = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, *argtypes)(vtbl[index])
    return fn(obj, *args)


def _release(obj) -> None:
    vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtbl[2])(obj)


def default_capture_id() -> str | None:
    enum = _create(CLSID_MMDeviceEnumerator, IID_IMMDeviceEnumerator)
    dev, pid = ctypes.c_void_p(), ctypes.c_void_p()
    try:
        _call(enum, 4, E_CAPTURE, 0, ctypes.byref(dev),
              argtypes=(ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)))  # GetDefaultAudioEndpoint
        _call(dev, 5, ctypes.byref(pid), argtypes=(ctypes.POINTER(ctypes.c_void_p),))  # IMMDevice::GetId
        return ctypes.wstring_at(pid)
    except OSError:
        return None  # no microphone at all
    finally:
        if pid:
            ctypes.windll.ole32.CoTaskMemFree(pid)
        if dev:
            _release(dev)
        _release(enum)


def set_default_capture(endpoint_id: str) -> None:
    policy = _create(CLSID_PolicyConfigClient, IID_IPolicyConfig)
    try:
        for role in ROLES:  # IPolicyConfig::SetDefaultEndpoint
            _call(policy, 13, endpoint_id, role, argtypes=(ctypes.c_wchar_p, ctypes.c_int))
    finally:
        _release(policy)


def capture_devices() -> dict[str, str]:
    """Active recording endpoints: id -> "Description (Interface)"."""
    import winreg
    out = {}
    try:
        root = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, CAPTURE_KEY)
    except OSError:
        return out
    with root:
        for i in range(winreg.QueryInfoKey(root)[0]):
            guid = winreg.EnumKey(root, i)
            try:
                with winreg.OpenKey(root, guid) as k:
                    if winreg.QueryValueEx(k, "DeviceState")[0] != 1:  # DEVICE_STATE_ACTIVE
                        continue
                with winreg.OpenKey(root, guid + r"\Properties") as props:
                    desc = winreg.QueryValueEx(props, PKEY_DESCRIPTION)[0]
                    iface = winreg.QueryValueEx(props, PKEY_INTERFACE)[0]
            except OSError:
                continue
            out[("{0.0.1.00000000}." + guid).lower()] = f"{desc} ({iface})"
    return out


def cable_capture_id() -> str | None:
    devices = capture_devices()
    for hint in CABLE_HINTS:
        for dev_id, name in devices.items():
            if name.startswith(hint):
                return dev_id
    return None


class DefaultMic:
    """Make the cable the default mic on claim(); put the user's previous mic back on release()."""

    def __init__(self, cfg: dict, save: callable):
        self.cfg, self.save = cfg, save
        self.active = False

    def claim(self) -> None:
        if sys.platform != "win32" or not self.cfg.get("auto_default_mic"):
            return
        try:
            cable = cable_capture_id()
            current = default_capture_id()
            if not cable:
                return
            if current and current.lower() != cable.lower():
                # Kept in the config too, so a crash doesn't lose the user's real microphone.
                if not self.cfg.get("mic_previous"):
                    self.cfg["mic_previous"] = current
                    self.save(self.cfg)
                set_default_capture(cable)
            self.active = True
        except OSError as e:
            print(f"[mic] could not set the default microphone: {e}")

    def release(self) -> None:
        prev = self.cfg.get("mic_previous")
        self.active = False
        if sys.platform != "win32" or not prev:
            return
        try:
            if prev.lower() in (d.lower() for d in capture_devices()):
                set_default_capture(prev)
        except OSError as e:
            print(f"[mic] could not restore the default microphone: {e}")
        self.cfg["mic_previous"] = None
        self.save(self.cfg)

    def status(self) -> dict:
        names = capture_devices() if sys.platform == "win32" else {}
        try:
            cur = default_capture_id() if sys.platform == "win32" else None
        except OSError:
            cur = None
        return {"enabled": bool(self.cfg.get("auto_default_mic")), "active": self.active,
                "current": names.get(cur.lower(), "") if cur else "",
                "previous": names.get((self.cfg.get("mic_previous") or "").lower(), "")}
