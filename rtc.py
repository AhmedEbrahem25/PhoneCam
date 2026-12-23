"""WebRTC receiver: the phone's camera (H.264, else VP8) and mic (Opus) arrive over UDP.

Signalling rides on the phone's existing WebSocket: the phone sends an offer with all of its
ICE candidates, we answer with ours. No STUN/TURN: phone and PC are on the same network.
"""
from __future__ import annotations

import asyncio
from typing import Callable

import av
import numpy as np
from aiortc import RTCConfiguration, RTCPeerConnection, RTCRtpReceiver, RTCSessionDescription
from aiortc.mediastreams import MediaStreamError


def audio_to_mono(frame: av.AudioFrame) -> np.ndarray:
    """Decoded Opus (packed s16, usually stereo) -> mono int16."""
    a = frame.to_ndarray()
    if frame.format.is_planar:
        a = a.mean(axis=0)
    else:
        a = a.reshape(-1, len(frame.layout.channels)).mean(axis=1)
    return a.astype(np.int16)


START_KBPS = 1500  # LAN: skip the slow ramp-up from ~300 kb/s that makes the first seconds blurry


def with_start_bitrate(sdp: str, kbps: int) -> str:
    """Hint Chrome's encoder (via the answer it receives) to start at `kbps` instead of ramping up."""
    out, in_video = [], False
    for line in sdp.split("\r\n"):
        if line.startswith("m="):
            in_video = line.startswith("m=video")
        if in_video and line.startswith("a=fmtp:") and "apt=" not in line:
            line += f";x-google-start-bitrate={kbps}"
        out.append(line)
    return "\r\n".join(out)


def negotiated_video_codec(sdp: str) -> str:
    """First payload type on the answer's video line is the codec the phone will send."""
    pt = None
    for line in sdp.splitlines():
        if line.startswith("m=video"):
            parts = line.split()
            pt = parts[3] if len(parts) > 3 else None
        elif pt and line.startswith(f"a=rtpmap:{pt} "):
            return line.split()[1].split("/")[0]
    return ""


class RtcSession:
    def __init__(self, on_video: Callable[[av.VideoFrame], None],
                 on_audio: Callable[[np.ndarray, int], None],
                 on_state: Callable[[str], None]):
        self.on_video, self.on_audio, self.on_state = on_video, on_audio, on_state
        self.pc: RTCPeerConnection | None = None
        self.codec = ""
        self._tasks: list[asyncio.Task] = []

    async def accept(self, offer_sdp: str) -> str:
        """Take the phone's offer, return our answer SDP."""
        await self.close()
        # No STUN: phone and PC share a LAN, and the default (Google's STUN server) adds ~5 s.
        pc = self.pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))

        @pc.on("track")
        def on_track(track):
            self._tasks.append(asyncio.create_task(self._pump(track)))

        @pc.on("connectionstatechange")
        async def on_state():
            if pc is self.pc:
                self.on_state(pc.connectionState)

        await pc.setRemoteDescription(RTCSessionDescription(sdp=offer_sdp, type="offer"))
        for t in pc.getTransceivers():
            if t.kind == "video":  # H.264 first: phones encode it in hardware
                codecs = RTCRtpReceiver.getCapabilities("video").codecs
                h264 = [c for c in codecs if c.mimeType.lower() == "video/h264"]
                t.setCodecPreferences(h264 + [c for c in codecs if c not in h264])
        await pc.setLocalDescription(await pc.createAnswer())
        self.codec = negotiated_video_codec(pc.localDescription.sdp)
        return with_start_bitrate(pc.localDescription.sdp, START_KBPS)

    async def _pump(self, track) -> None:
        try:
            while True:
                frame = await track.recv()
                if track.kind == "video":
                    self.on_video(frame)
                else:
                    self.on_audio(audio_to_mono(frame), frame.sample_rate)
        except (MediaStreamError, asyncio.CancelledError):
            pass

    async def close(self) -> None:
        pc, self.pc = self.pc, None
        for t in self._tasks:
            t.cancel()
        self._tasks.clear()
        if pc is not None:
            try:
                await pc.close()
            except Exception:
                pass
