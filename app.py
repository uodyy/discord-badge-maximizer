#!/usr/bin/env python3
from __future__ import annotations

import base64
import json
import os
import random
import re
import select
import socket
import ssl
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

# =========================================================
# ⚙️ آيدي الخادم والروم مدموجين هنا (بدون توكنات)
# =========================================================
GUILD_ID   = "701688616614625360"
CHANNEL_ID = "1414687975974895636"
PORT = int(os.environ.get("PORT", 10000))

# التوكنات تُقرأ من Render Environment Variables
MAIN_TOKEN = (os.environ.get("MAIN_TOKEN") or os.environ.get("DISCORD_TOKEN") or "").strip()
ALT_TOKEN  = (os.environ.get("ALT_TOKEN") or os.environ.get("VIEWER_TOKEN") or "").strip()
# =========================================================

try:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    HAS_CRYPTO = True
except Exception:
    HAS_CRYPTO = False

try:
    import dave
    HAS_DAVE = True
except Exception:
    HAS_DAVE = False

ME_URL = "https://discord.com/api/v9/users/@me?with_analytics_token=true"
USERS_URL = "https://discord.com/api/v9/users"
PROPERTIES_URL = "https://cordapi.dolfi.es/api/v2/properties/windows"
GATEWAY_URL = "gateway.discord.gg"

CLIENT_VERSION = "1.0.9253"
CLIENT_BUILD_NUMBER = 594031
NATIVE_BUILD_NUMBER = 88414
OS_VERSION = "10.0.26200"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) discord/1.0.9253 Chrome/148.0.7778.280 "
    "Electron/42.7.1 Safari/537.36"
)
AUTH_MAX_AGE = 12 * 3600

OPUS_SILENCE = b"\xf8\xff\xfe"


def _user_id_from_token(token: str) -> str:
    try:
        first = token.split(".", 1)[0]
        pad = "=" * (-len(first) % 4)
        return base64.b64decode(first + pad).decode("utf-8")
    except Exception:
        return ""


class Console:
    RED = "\x1b[91m"
    ORANGE = "\x1b[38;5;208m"
    GREEN = "\x1b[92m"
    YELLOW = "\x1b[93m"
    CYAN = "\x1b[96m"
    WHITE = "\x1b[97m"
    GREY = "\x1b[90m"
    MAGENTA = "\x1b[95m"
    RESET = "\x1b[0m"

    def _stamp(self) -> str:
        return f"{self.GREY}{time.strftime('%H:%M:%S')}{self.RESET}"

    def _line(self, glyph: str, target: str, detail: str, color: str) -> None:
        print(f"  {self._stamp()} {glyph} {self.WHITE}{target}{self.RESET} {self.GREY}·{self.RESET} {color}{detail}{self.RESET}", flush=True)

    def ok(self, target: str, detail: str) -> None:
        self._line(f"{self.GREEN}✓{self.RESET}", target, detail, self.GREEN)

    def live(self, target: str, detail: str) -> None:
        self._line(f"{self.MAGENTA}●{self.RESET}", target, detail, self.MAGENTA)

    def warn(self, target: str, detail: str) -> None:
        self._line(f"{self.YELLOW}!{self.RESET}", target, detail, self.YELLOW)

    def err(self, target: str, detail: str) -> None:
        self._line(f"{self.RED}✗{self.RESET}", target, detail, self.RED)

    def info(self, target_or_detail: str, detail: str = "") -> None:
        if detail:
            self._line(f"{self.CYAN}ℹ{self.RESET}", target_or_detail, detail, self.WHITE)
        else:
            print(f"  {self._stamp()} {self.GREY}·{self.RESET} {self.WHITE}{target_or_detail}{self.RESET}", flush=True)

    def rule(self, char: str = "─", color: str | None = None) -> None:
        c = color if color is not None else self.CYAN
        print(f"{c}{char * 50}{self.RESET}", flush=True)


@dataclass
class State:
    token: str = ""
    cookie: str = "bypassed"
    fingerprint: str = ""
    analytics_token: str = ""
    fetched_at: int = 0
    total_stream_hours_claimed: float = 0.0
    total_stream_sessions: int = 0
    last_guild_id: str = GUILD_ID
    last_channel_id: str = CHANNEL_ID
    viewer_token: str = ""

    @classmethod
    def load(cls) -> "State":
        main_tok = (os.environ.get("MAIN_TOKEN") or os.environ.get("DISCORD_TOKEN") or "").strip()
        alt_tok = (os.environ.get("ALT_TOKEN") or os.environ.get("VIEWER_TOKEN") or "").strip()
        return cls(
            token=main_tok,
            cookie="bypassed",
            viewer_token=alt_tok,
            last_guild_id=GUILD_ID,
            last_channel_id=CHANNEL_ID,
            fetched_at=0,
        )

    def save(self) -> None:
        pass

    @property
    def is_stale(self) -> bool:
        return not self.analytics_token or (time.time() - self.fetched_at) > AUTH_MAX_AGE

    @property
    def has_cookie(self) -> bool:
        return True

    @property
    def has_token(self) -> bool:
        return bool(self.token.strip())

    @property
    def has_viewer_token(self) -> bool:
        return bool(self.viewer_token.strip())


def _local_props() -> dict:
    return {
        "os": "Windows",
        "browser": "Discord Client",
        "release_channel": "stable",
        "client_version": CLIENT_VERSION,
        "os_version": OS_VERSION,
        "os_arch": "x64",
        "app_arch": "x64",
        "system_locale": "en-US",
        "has_client_mods": False,
        "browser_user_agent": USER_AGENT,
        "browser_version": "42.7.1",
        "os_sdk_version": "26200",
        "client_build_number": CLIENT_BUILD_NUMBER,
        "native_build_number": NATIVE_BUILD_NUMBER,
        "client_event_source": None,
        "client_app_state": "focused",
    }


def build_super_props(launch_signature: str, heartbeat_session: str) -> tuple[str, dict]:
    try:
        req = urllib.request.Request(
            PROPERTIES_URL,
            method="POST",
            data=b"{}",
            headers={"content-type": "application/json", "user-agent": USER_AGENT},
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            props = json.loads(resp.read().decode("utf-8"))["properties"]
    except Exception:
        props = _local_props()
    props["client_launch_id"] = str(uuid.uuid4())
    props["launch_signature"] = launch_signature
    props["client_heartbeat_session_id"] = heartbeat_session
    raw = json.dumps(props, separators=(",", ":")).encode("utf-8")
    return base64.b64encode(raw).decode("ascii"), props


def _read_analytics_token(auth_token: str, super_props: str) -> str:
    req = urllib.request.Request(
        ME_URL,
        headers={
            "authorization": auth_token,
            "user-agent": USER_AGENT,
            "x-super-properties": super_props,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"token rejected (HTTP {exc.code})") from exc
    return data.get("analytics_token") or "none"


def ensure_token(state: State, super_props: str) -> None:
    if not state.is_stale:
        return
    state.analytics_token = _read_analytics_token(state.token, super_props)
    state.fetched_at = int(time.time())
    state.save()


@dataclass(frozen=True)
class Session:
    heartbeat_session: str
    launch_signature: str
    super_props: str
    props_dict: dict

    @classmethod
    def new(cls) -> "Session":
        hb = str(uuid.uuid4())
        sig = str(uuid.uuid4())
        b64_props, raw_props = build_super_props(sig, hb)
        return cls(hb, sig, b64_props, raw_props)


class MiniWebSocket:
    def __init__(self, host: str, port: int = 443, path: str = "/") -> None:
        host_clean = host.replace("wss://", "").replace("https://", "").rstrip("/")
        if ":" in host_clean:
            h, p = host_clean.split(":", 1)
            self.host = h
            self.port = int(p) if p.isdigit() else port
        else:
            self.host = host_clean
            self.port = port
        self.path = path
        self.sock: ssl.SSLSocket | None = None
        self.closed = True
        self._lock = threading.RLock()

    def connect(self) -> None:
        raw_sock = socket.create_connection((self.host, self.port), timeout=15)
        ctx = ssl.create_default_context()
        self.sock = ctx.wrap_socket(raw_sock, server_hostname=self.host)
        sec_key = base64.b64encode(os.urandom(16)).decode("ascii")
        host_hdr = self.host if self.port == 443 else f"{self.host}:{self.port}"
        req = (
            f"GET {self.path} HTTP/1.1\r\n"
            f"Host: {host_hdr}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {sec_key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n"
            f"User-Agent: {USER_AGENT}\r\n\r\n"
        )
        self.sock.sendall(req.encode("utf-8"))
        header_data = b""
        while b"\r\n\r\n" not in header_data:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("failed handshake")
            header_data += chunk
        first_line = header_data.split(b"\r\n")[0].decode("utf-8", "ignore")
        if "101" not in first_line:
            raise ConnectionError(f"handshake rejected: {first_line}")
        self.closed = False

    def send(self, data: str) -> None:
        with self._lock:
            if self.closed or not self.sock:
                raise ConnectionError("socket closed")
            payload = data.encode("utf-8")
            length = len(payload)
            mask_key = os.urandom(4)
            header = bytearray([0x81])
            if length <= 125:
                header.append(0x80 | length)
            elif length <= 65535:
                header.append(0x80 | 126)
                header.extend(length.to_bytes(2, "big"))
            else:
                header.append(0x80 | 127)
                header.extend(length.to_bytes(8, "big"))
            header.extend(mask_key)
            masked = bytearray(payload[i] ^ mask_key[i % 4] for i in range(length))
            self.sock.sendall(header + masked)

    def send_binary(self, data: bytes) -> None:
        with self._lock:
            if self.closed or not self.sock:
                raise ConnectionError("socket closed")
            length = len(data)
            mask_key = os.urandom(4)
            header = bytearray([0x82])
            if length <= 125:
                header.append(0x80 | length)
            elif length <= 65535:
                header.append(0x80 | 126)
                header.extend(length.to_bytes(2, "big"))
            else:
                header.append(0x80 | 127)
                header.extend(length.to_bytes(8, "big"))
            header.extend(mask_key)
            masked = bytearray(data[i] ^ mask_key[i % 4] for i in range(length))
            self.sock.sendall(header + masked)

    def _recv_exact(self, n: int) -> bytes:
        buf = bytearray()
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("socket closed during read")
            buf.extend(chunk)
        return bytes(buf)

    def recv(self, timeout: float = 5.0) -> dict | None:
        if self.closed or not self.sock:
            return None
        try:
            r, _, _ = select.select([self.sock], [], [], timeout)
            if not r:
                return None
            head = self._recv_exact(2)
        except Exception:
            self.close()
            return None
        opcode = head[0] & 0x0F
        if opcode == 0x8:
            code = 0
            reason = ""
            try:
                c_len = head[1] & 0x7F
                if c_len >= 2:
                    p = self._recv_exact(c_len)
                    code = struct.unpack(">H", p[:2])[0]
                    reason = p[2:].decode("utf-8", "ignore")
            except Exception:
                pass
            self.close()
            return {"op": "close", "code": code, "reason": reason}
        if opcode == 0x9:
            try:
                with self._lock:
                    if self.sock and not self.closed:
                        pong = bytearray([0x8A, 0x80])
                        pong.extend(os.urandom(4))
                        self.sock.sendall(pong)
            except Exception:
                self.close()
            return {"op": "ping"}
        length = head[1] & 0x7F
        try:
            if length == 126:
                ext = self._recv_exact(2)
                length = int.from_bytes(ext, "big")
            elif length == 127:
                ext = self._recv_exact(8)
                length = int.from_bytes(ext, "big")
            payload = self._recv_exact(length)
            if opcode == 0x2:
                return {"op": "binary", "data": payload}
            return json.loads(payload.decode("utf-8"))
        except Exception:
            self.close()
            return None

    def close(self) -> None:
        self.closed = True
        with self._lock:
            if self.sock:
                try:
                    self.sock.close()
                except Exception:
                    pass
                self.sock = None


class MediaStreamPump:
    def __init__(self, voice_conn: "VoiceConnection", video_path: str, console: Console) -> None:
        self.conn = voice_conn
        self.video_path = video_path
        self.console = console
        self.running = False
        self.v_proc = None
        self.a_proc = None
        self.v_thread = None
        self.a_thread = None

    def _send_rtcp_sr(self, cipher: AESGCM, ssrc: int, rtp_ts: int, pkt_count: int, byte_count: int) -> None:
        ntp_now = time.time() + 2208988800.0
        ntp_msw = int(ntp_now)
        ntp_lsw = int((ntp_now - ntp_msw) * 0x100000000) & 0xFFFFFFFF
        header = struct.pack(">BBHI", 0x80, 200, 6, ssrc)
        payload = struct.pack(">IIIII", ntp_msw, ntp_lsw, rtp_ts & 0xFFFFFFFF, pkt_count & 0xFFFFFFFF, byte_count & 0xFFFFFFFF)
        with self.conn._nonce_lock:
            self.conn.nonce_counter += 1
            cnt = self.conn.nonce_counter
        nonce = struct.pack(">I", cnt) + b"\x00" * 8
        enc_sr = cipher.encrypt(nonce, payload, header)
        rtcp_packet = header + enc_sr + struct.pack(">I", cnt)
        try:
            self.conn.udp_sock.sendto(rtcp_packet, (self.conn.voice_ip, self.conn.voice_port))
        except Exception:
            pass

    def start(self) -> bool:
        if not os.path.exists(self.video_path) or not HAS_CRYPTO or not self.conn.secret_key or not self.conn.udp_sock:
            return False
        try:
            self.running = True
            v_cmd = [
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-stream_loop", "-1", "-i", self.video_path,
                "-r", "30", "-vf", "scale=848:480", "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency",
                "-threads", "1", "-b:v", "1200k", "-maxrate", "1200k", "-bufsize", "2400k",
                "-g", "30", "-keyint_min", "30", "-sc_threshold", "0", "-bf", "0", "-b_strategy", "0", "-flags", "+low_delay",
                "-force_key_frames", "expr:gte(t,n_forced*1)", "-profile:v", "baseline", "-level", "3.1",
                "-pix_fmt", "yuv420p", "-bsf:v", "h264_mp4toannexb,dump_extra=freq=keyframe,h264_metadata=aud=insert",
                "-an", "-f", "h264", "pipe:1"
            ]
            a_cmd = [
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-stream_loop", "-1", "-i", self.video_path,
                "-vn", "-c:a", "libopus", "-ar", "48000", "-ac", "2", "-b:a", "64k", "-frame_duration", "20", "-f", "opus", "pipe:1"
            ]
            self.v_proc = subprocess.Popen(v_cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=1048576)
            self.a_proc = subprocess.Popen(a_cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=65536)
            self.v_thread = threading.Thread(target=self._pump_video, daemon=True)
            self.a_thread = threading.Thread(target=self._pump_audio, daemon=True)
            self.v_thread.start()
            self.a_thread.start()
            self.console.ok("stream", f"transmitting real video from {os.path.basename(self.video_path)}")
            return True
        except Exception:
            self.stop()
            return False

    def _pump_video(self) -> None:
        cipher = AESGCM(self.conn.secret_key[:32])
        v_seq = random.randint(0, 0x7FFF)
        v_ts = random.randint(0, 0x7FFFFFFF)
        video_ssrc = self.conn.video_ssrc or (self.conn.ssrc + 1)
        buf = bytearray()
        cur_frame: list[bytes] = []
        next_time = time.monotonic()
        frame_interval = 1.0 / 30.0
        v_pkts = 0
        v_bytes = 0
        last_sr = time.monotonic()

        def send_frame(nalus: list[bytes]) -> None:
            nonlocal v_seq, v_ts, next_time, v_pkts, v_bytes, last_sr
            if not nalus or not self.running:
                return
            for n_idx, data in enumerate(nalus):
                is_last_nalu = (n_idx == len(nalus) - 1)
                ntype = data[0] & 0x1F
                if len(data) <= 1100:
                    marker = 0x80 if is_last_nalu else 0x00
                    rtp_hdr = struct.pack(">BBHII", 0x90, marker | 101, v_seq & 0xFFFF, v_ts & 0xFFFFFFFF, video_ssrc)
                    packet_header = rtp_hdr + b"\xbe\xde\x00\x01"
                    plaintext = b"\x51\x00\x00\x00" + data
                    with self.conn._nonce_lock:
                        self.conn.nonce_counter += 1
                        cnt = self.conn.nonce_counter
                    nonce = struct.pack(">I", cnt) + b"\x00" * 8
                    enc = cipher.encrypt(nonce, plaintext, packet_header)
                    packet = packet_header + enc + struct.pack(">I", cnt)
                    try:
                        self.conn.udp_sock.sendto(packet, (self.conn.voice_ip, self.conn.voice_port))
                        v_pkts += 1
                        v_bytes += len(packet)
                    except Exception:
                        pass
                    v_seq = (v_seq + 1) & 0xFFFF
                else:
                    fnri = data[0] & 0xE0
                    fu_ind = fnri | 28
                    body = data[1:]
                    csize = 1100
                    total_chunks = (len(body) + csize - 1) // csize
                    for idx in range(total_chunks):
                        c = body[idx * csize : (idx + 1) * csize]
                        fu_hdr = (0x80 | ntype) if idx == 0 else ((0x40 | ntype) if idx == total_chunks - 1 else ntype)
                        fu_payload = bytes([fu_ind, fu_hdr]) + c
                        is_last_packet = is_last_nalu and (idx == total_chunks - 1)
                        marker = 0x80 if is_last_packet else 0x00
                        rtp_hdr = struct.pack(">BBHII", 0x90, marker | 101, v_seq & 0xFFFF, v_ts & 0xFFFFFFFF, video_ssrc)
                        packet_header = rtp_hdr + b"\xbe\xde\x00\x01"
                        plaintext = b"\x51\x00\x00\x00" + fu_payload
                        with self.conn._nonce_lock:
                            self.conn.nonce_counter += 1
                            cnt = self.conn.nonce_counter
                        nonce = struct.pack(">I", cnt) + b"\x00" * 8
                        enc = cipher.encrypt(nonce, plaintext, packet_header)
                        packet = packet_header + enc + struct.pack(">I", cnt)
                        try:
                            self.conn.udp_sock.sendto(packet, (self.conn.voice_ip, self.conn.voice_port))
                            v_pkts += 1
                            v_bytes += len(packet)
                        except Exception:
                            pass
                        v_seq = (v_seq + 1) & 0xFFFF
            v_ts = (v_ts + 3000) & 0xFFFFFFFF
            now = time.monotonic()
            if now - last_sr >= 1.0:
                self._send_rtcp_sr(cipher, video_ssrc, v_ts, v_pkts, v_bytes)
                last_sr = now
            delay = next_time - now
            if delay > 0:
                time.sleep(delay)
            elif delay < -0.1:
                next_time = now
            next_time += frame_interval

        while self.running and self.v_proc and self.v_proc.stdout:
            try:
                chunk = self.v_proc.stdout.read(4096)
                if not chunk:
                    break
                buf.extend(chunk)
                while True:
                    p4 = buf.find(b"\x00\x00\x00\x01", 4)
                    p3 = buf.find(b"\x00\x00\x01", 3)
                    positions = [p for p in (p4, p3) if p != -1]
                    if not positions:
                        break
                    next_pos = min(positions)
                    nalu = bytes(buf[:next_pos])
                    buf = buf[next_pos:]
                    sc_len = 4 if nalu.startswith(b"\x00\x00\x00\x01") else 3
                    data = nalu[sc_len:]
                    if not data:
                        continue
                    ntype = data[0] & 0x1F
                    if ntype == 9:
                        if cur_frame:
                            send_frame(cur_frame)
                            cur_frame = []
                    else:
                        cur_frame.append(data)
            except Exception:
                break
        if cur_frame:
            send_frame(cur_frame)

    def _pump_audio(self) -> None:
        cipher = AESGCM(self.conn.secret_key[:32])
        a_seq = random.randint(0, 0x7FFF)
        a_ts = random.randint(0, 0x7FFFFFFF)
        buf = bytearray()
        next_time = time.monotonic()
        a_pkts = 0
        a_bytes = 0
        last_a_sr = time.monotonic()
        while self.running and self.a_proc and self.a_proc.stdout:
            try:
                chunk = self.a_proc.stdout.read(4096)
                if not chunk:
                    break
                buf.extend(chunk)
                while len(buf) >= 27:
                    if buf[:4] != b"OggS":
                        idx = buf.find(b"OggS")
                        if idx == -1:
                            buf.clear()
                            break
                        buf = buf[idx:]
                        if len(buf) < 27:
                            break
                    n_segs = buf[26]
                    if len(buf) < 27 + n_segs:
                        break
                    seg_table = buf[27 : 27 + n_segs]
                    body_len = sum(seg_table)
                    if len(buf) < 27 + n_segs + body_len:
                        break
                    body = buf[27 + n_segs : 27 + n_segs + body_len]
                    buf = buf[27 + n_segs + body_len:]
                    offset = 0
                    cur_pkt = bytearray()
                    for s in seg_table:
                        cur_pkt.extend(body[offset : offset + s])
                        offset += s
                        if s < 255:
                            p = bytes(cur_pkt)
                            cur_pkt = bytearray()
                            if p.startswith(b"OpusHead") or p.startswith(b"OpusTags"):
                                continue
                            rtp = struct.pack(">BBHII", 0x80, 120, a_seq & 0xFFFF, a_ts & 0xFFFFFFFF, self.conn.ssrc)
                            with self.conn._nonce_lock:
                                self.conn.nonce_counter += 1
                                cnt = self.conn.nonce_counter
                            nonce = struct.pack(">I", cnt) + b"\x00" * 8
                            enc = cipher.encrypt(nonce, p, rtp)
                            packet = rtp + enc + struct.pack(">I", cnt)
                            try:
                                self.conn.udp_sock.sendto(packet, (self.conn.voice_ip, self.conn.voice_port))
                                a_pkts += 1
                                a_bytes += len(packet)
                            except Exception:
                                pass
                            a_seq = (a_seq + 1) & 0xFFFF
                            a_ts = (a_ts + 960) & 0xFFFFFFFF
                            now = time.monotonic()
                            if now - last_a_sr >= 1.0:
                                self._send_rtcp_sr(cipher, self.conn.ssrc, a_ts, a_pkts, a_bytes)
                                last_a_sr = now
                            delay = next_time - now
                            if delay > 0:
                                time.sleep(delay)
                            elif delay < -0.1:
                                next_time = now
                            next_time += 0.020
            except Exception:
                break

    def stop(self) -> None:
        self.running = False
        for proc_attr in ("v_proc", "a_proc"):
            p = getattr(self, proc_attr)
            if p:
                try:
                    p.terminate()
                    p.wait(timeout=1.0)
                except Exception:
                    pass
                setattr(self, proc_attr, None)


class VoiceConnection:
    def __init__(
        self, endpoint: str, server_id: str, user_id: str, session_id: str,
        token: str, console: Console, label: str = "voice", is_stream: bool = False,
        stream_key: str = "", channel_id: str = "",
    ) -> None:
        cleaned = endpoint.replace("wss://", "").replace("https://", "").rstrip("/")
        if ":" in cleaned:
            self.host, port_str = cleaned.split(":", 1)
            self.port = int(port_str) if port_str.isdigit() else 443
        else:
            self.host = cleaned
            self.port = 443
        self.endpoint = f"{self.host}:{self.port}"
        self.server_id = server_id
        self.user_id = user_id
        self.session_id = session_id
        self.token = token
        self.console = console
        self.label = label
        self.is_stream = is_stream
        self.stream_key = stream_key
        self.channel_id = channel_id

        self.ws: MiniWebSocket | None = None
        self.udp_sock: socket.socket | None = None
        self.ssrc = 0
        self.video_ssrc = 0
        self.rtx_ssrc = 0
        self.voice_ip = ""
        self.voice_port = 0
        self.external_ip = ""
        self.external_port = 0
        self.secret_key = b""
        self.encryption_mode = ""
        self.heartbeat_interval = 13.75
        self.running = False
        self.closed = False
        self.nonce_counter = 0
        self._nonce_lock = threading.Lock()
        self._media_pump: MediaStreamPump | None = None
        self._hb_thread: threading.Thread | None = None
        self._audio_thread: threading.Thread | None = None
        self.connected_users: set[str] = set()
        self.dave_session: Any = None
        self.dave_encryptor: Any = None
        self.dave_protocol_version = 0

    def connect(self) -> bool:
        C = self.console
        try:
            self.ws = MiniWebSocket(self.host, port=self.port, path="/?v=7")
            self.ws.connect()
        except Exception as exc:
            C.err(self.label, f"ws connect failed: {exc}")
            return False
        msg = self._recv_op(8, timeout=10)
        if not msg:
            C.err(self.label, "no Hello from voice server")
            return False
        self.heartbeat_interval = msg.get("d", {}).get("heartbeat_interval", 13750) / 1000.0

        identify_d: dict[str, Any] = {
            "server_id": self.server_id,
            "user_id": self.user_id,
            "session_id": self.session_id,
            "token": self.token,
            "max_dave_protocol_version": 1,
        }
        if self.is_stream:
            if self.stream_key:
                identify_d["stream_key"] = self.stream_key
            identify_d["video"] = True
            identify_d["streams"] = [{"type": "screen", "rid": "100", "quality": 100}]
        self.ws.send(json.dumps({"op": 0, "d": identify_d}))

        msg = self._recv_op(2, timeout=10)
        if not msg:
            C.err(self.label, "no Ready from voice server")
            return False
        d = msg.get("d", {})
        self.ssrc = d.get("ssrc", 0)
        streams = d.get("streams", [])
        if streams and isinstance(streams, list):
            st = streams[0]
            self.video_ssrc = st.get("ssrc", self.ssrc + 1)
            self.rtx_ssrc = st.get("rtx_ssrc", self.video_ssrc + 1)
        else:
            self.video_ssrc = self.ssrc + 1
            self.rtx_ssrc = self.ssrc + 2
        self.voice_ip = d.get("ip", "")
        self.voice_port = d.get("port", 0)
        modes = d.get("modes", [])
        for mode in ("aead_aes256_gcm_rtpsize", "aead_xchacha20_poly1305_rtpsize", "xsalsa20_poly1305_lite", "xsalsa20_poly1305"):
            if mode in modes:
                self.encryption_mode = mode
                break
        if not self.encryption_mode and modes:
            self.encryption_mode = modes[0]

        if not self._udp_discovery():
            C.warn(self.label, "UDP discovery failed, using fallback IP")
            self.external_ip = "127.0.0.1"
            self.external_port = random.randint(10000, 60000)

        codecs = [{"name": "opus", "type": "audio", "priority": 1000, "payload_type": 120}]
        if self.is_stream:
            codecs.append({"name": "H264", "type": "video", "priority": 1000, "payload_type": 101, "rtx_payload_type": 102, "encode": True, "decode": True})
            codecs.append({"name": "VP8", "type": "video", "priority": 2000, "payload_type": 103, "rtx_payload_type": 104, "encode": True, "decode": True})

        self.ws.send(json.dumps({
            "op": 1,
            "d": {
                "protocol": "udp",
                "data": {"address": self.external_ip, "port": self.external_port, "mode": self.encryption_mode},
                "codecs": codecs,
            },
        }))
        msg = self._recv_op(4, timeout=10)
        if msg:
            d = msg.get("d", {})
            self.secret_key = bytes(d.get("secret_key", []))
            self.encryption_mode = d.get("mode", self.encryption_mode)
            a_codec = d.get("audio_codec", "opus")
            v_codec = d.get("video_codec", "none")
            self.dave_protocol_version = d.get("dave_protocol_version", 0)
            C.ok(self.label, f"media route ready (audio={a_codec}, video={v_codec}, mode={self.encryption_mode})")
        self.running = True
        return True

    def _recv_op(self, target_op: int, timeout: float = 10) -> dict | None:
        deadline = time.time() + timeout
        while time.time() < deadline:
            remaining = max(0.1, deadline - time.time())
            msg = self.ws.recv(timeout=min(remaining, 2.0))
            if msg is None:
                if self.ws.closed:
                    return None
                continue
            if msg.get("op") == "close":
                return None
            if msg.get("op") == target_op:
                return msg
            if msg.get("op") == 3:
                self._send_heartbeat()
        return None

    def _send_heartbeat(self) -> None:
        if self.ws and not self.ws.closed:
            try:
                self.ws.send(json.dumps({"op": 3, "d": int(time.time() * 1000)}))
            except Exception:
                pass

    def _udp_discovery(self) -> bool:
        try:
            self.udp_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self.udp_sock.settimeout(5)
            packet = bytearray(74)
            struct.pack_into(">HHI", packet, 0, 0x0001, 70, self.ssrc)
            self.udp_sock.sendto(bytes(packet), (self.voice_ip, self.voice_port))
            data, _ = self.udp_sock.recvfrom(256)
            if len(data) < 74:
                return False
            ip_end = data.index(0, 8)
            self.external_ip = data[8:ip_end].decode("utf-8")
            self.external_port = struct.unpack_from(">H", data, 72)[0]
            return bool(self.external_ip)
        except Exception:
            if self.udp_sock:
                try:
                    self.udp_sock.close()
                except Exception:
                    pass
                self.udp_sock = None
            return False

    def start_heartbeat(self) -> None:
        def _loop():
            if str(self.user_id):
                self.connected_users.add(str(self.user_id))
            last_hb = time.time()
            while self.running and self.ws and not self.ws.closed:
                now = time.time()
                if now - last_hb >= self.heartbeat_interval:
                    self._send_heartbeat()
                    last_hb = now
                try:
                    msg = self.ws.recv(timeout=1.0)
                    if not msg:
                        continue
                    op = msg.get("op")
                    if op == 3:
                        self._send_heartbeat()
                        last_hb = time.time()
                    elif op == 11:
                        d = msg.get("d") or {}
                        for uid in d.get("user_ids", []):
                            self.connected_users.add(str(uid))
                        if str(self.user_id):
                            self.connected_users.add(str(self.user_id))
                    elif op == 13:
                        d = msg.get("d") or {}
                        self.connected_users.discard(str(d.get("user_id", "")))
                    elif op == 21:
                        d = msg.get("d") or {}
                        t_id = d.get("transition_id")
                        if t_id is not None:
                            try:
                                self.ws.send(json.dumps({"op": 23, "d": {"transition_id": t_id}}))
                            except Exception:
                                pass
                    elif op == "close":
                        self.running = False
                        self.closed = True
                        break
                except Exception:
                    pass
        self._hb_thread = threading.Thread(target=_loop, daemon=True)
        self._hb_thread.start()

    def send_speaking(self, speaking: bool = True, is_video: bool = True) -> None:
        if self.ws and not self.ws.closed:
            try:
                mask = (2 if speaking else 0) if self.is_stream else ((5 if (speaking and is_video) else (1 if speaking else 0)))
                self.ws.send(json.dumps({"op": 5, "d": {"speaking": mask, "delay": 0, "ssrc": self.ssrc}}))
            except Exception:
                pass

    def start_media_stream(self, video_path: str) -> bool:
        if self._media_pump:
            self._media_pump.stop()
        self._media_pump = MediaStreamPump(self, video_path, self.console)
        return self._media_pump.start()

    def stop_media_stream(self) -> None:
        if self._media_pump:
            self._media_pump.stop()
            self._media_pump = None

    def start_silence_pump(self) -> None:
        if not self.udp_sock or not self.secret_key:
            return

        def _pump():
            seq = 0
            ts = 0
            while self.running:
                try:
                    if self._media_pump and self._media_pump.running:
                        time.sleep(1.0)
                        continue
                    if HAS_CRYPTO and "aes256_gcm" in self.encryption_mode:
                        self._send_encrypted_silence_gcm(seq, ts)
                    else:
                        keepalive = struct.pack(">I", seq) + b"\xc9"
                        try:
                            self.udp_sock.sendto(keepalive, (self.voice_ip, self.voice_port))
                        except Exception:
                            pass
                    seq = (seq + 1) & 0xFFFF
                    ts = (ts + 960) & 0xFFFFFFFF
                    time.sleep(1.0)
                except Exception:
                    break
        self._audio_thread = threading.Thread(target=_pump, daemon=True)
        self._audio_thread.start()

    def _send_encrypted_silence_gcm(self, seq: int, ts: int) -> None:
        if self._media_pump and self._media_pump.running:
            return
        if not self.udp_sock or not self.secret_key:
            return
        try:
            rtp_header = struct.pack(">BBHII", 0x80, 0x78, seq & 0xFFFF, ts & 0xFFFFFFFF, self.ssrc)
            with self._nonce_lock:
                self.nonce_counter += 1
                cnt = self.nonce_counter
            nonce = struct.pack(">I", cnt) + b"\x00" * 8
            cipher = AESGCM(self.secret_key[:32])
            encrypted = cipher.encrypt(nonce, OPUS_SILENCE, rtp_header)
            packet = rtp_header + encrypted + struct.pack(">I", cnt)
            self.udp_sock.sendto(packet, (self.voice_ip, self.voice_port))
        except Exception:
            pass

    def close(self) -> None:
        self.running = False
        self.closed = True
        self.stop_media_stream()
        if self.udp_sock:
            try:
                self.udp_sock.close()
            except Exception:
                pass
        if self.ws:
            self.ws.close()


PERMISSION_ADMINISTRATOR = 1 << 3
PERMISSION_STREAM = 1 << 9
PERMISSION_VIEW_CHANNEL = 1 << 10
PERMISSION_CONNECT = 1 << 20


def _discord_api_get(url: str, token: str, super_props: str = "") -> tuple[int, dict]:
    headers = {"authorization": token, "user-agent": USER_AGENT}
    if super_props:
        headers["x-super-properties"] = super_props
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read().decode("utf-8"))
        except Exception:
            return exc.code, {"message": str(exc.reason)}
    except Exception as exc:
        return 0, {"message": str(exc)}


def format_timer(seconds: float | int) -> str:
    total_secs = max(0, int(seconds))
    h = total_secs // 3600
    m = (total_secs % 3600) // 60
    s = total_secs % 60
    return f"{h:02d}h:{m:02d}m:{s:02d}s"


def extract_channel_id(raw_input: str) -> str:
    raw = (raw_input or "").strip()
    m = re.search(r"channels/(?:\d+|@me)/(\d{17,21})", raw)
    if m:
        return m.group(1)
    all_snowflakes = re.findall(r"\d{17,21}", raw)
    if all_snowflakes:
        return all_snowflakes[-1]
    return raw


def validate_stream_target(token: str, super_props: str, channel_id: str, console: Console, guild_id: str = "") -> tuple[bool, str, str]:
    C = console
    cid = extract_channel_id(channel_id)
    if not cid.isdigit():
        return False, "", "invalid channel id"
    status, _ = _discord_api_get("https://discord.com/api/v9/users/@me", token, super_props)
    if status != 200:
        C.err("auth", f"could not reach discord API (HTTP {status})")
        return False, "", "api error"
    ch_status, ch_data = _discord_api_get(f"https://discord.com/api/v9/channels/{cid}", token, super_props)
    if ch_status != 200:
        C.err("channel", f"channel not found ({cid})")
        return False, "", "channel not found"
    ch_name = ch_data.get("name", "channel")
    resolved_guild_id = str(ch_data.get("guild_id", ""))
    if ch_data.get("type") not in (2, 13):
        C.err("channel", f"'{ch_name}' is not a voice channel")
        return False, "", "not voice channel"
    C.ok("server", f"server verified ({resolved_guild_id})")
    C.ok("channel", f"voice channel verified: #{ch_name}")
    return True, resolved_guild_id, ch_name


class ViewerEngine:
    def __init__(self, token: str, console: Console) -> None:
        self.token = token.strip()
        self.console = console
        self.ws: MiniWebSocket | None = None
        self.running = False
        self.guild_id = ""
        self.channel_id = ""
        self.stream_key = ""
        self.user_id = ""
        self.username = ""
        self.heartbeat_interval = 41.25
        self.sequence: int | None = None
        self._thread: threading.Thread | None = None
        self._is_watching = False

    def start(self, guild_id: str, channel_id: str) -> None:
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.running = True
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def watch(self, stream_key: str) -> None:
        self.stream_key = stream_key
        if not self.ws or self.ws.closed:
            return
        try:
            self.ws.send(json.dumps({"op": 20, "d": {"stream_key": stream_key}}))
            if not self._is_watching:
                self._is_watching = True
                self.console.ok("viewer", f"alt account ({self.username or 'alt'}) watching stream")
        except Exception:
            pass

    def _run(self) -> None:
        C = self.console
        while self.running:
            try:
                self.ws = MiniWebSocket(GATEWAY_URL, path="/?v=9&encoding=json")
                self.ws.connect()
                last_hb = time.time()
                while self.running and self.ws and not self.ws.closed:
                    now = time.time()
                    if now - last_hb > self.heartbeat_interval:
                        self.ws.send(json.dumps({"op": 1, "d": self.sequence}))
                        last_hb = now
                    msg = self.ws.recv(timeout=1.0)
                    if not msg:
                        continue
                    if isinstance(msg, dict) and msg.get("op") == "close":
                        break
                    op = msg.get("op")
                    s = msg.get("s")
                    t = msg.get("t")
                    d = msg.get("d") or {}
                    if s is not None:
                        self.sequence = s
                    if op == 10:
                        self.heartbeat_interval = d.get("heartbeat_interval", 41250) / 1000.0
                        last_hb = time.time()
                        self.ws.send(json.dumps({"op": 1, "d": self.sequence}))
                        self.ws.send(json.dumps({
                            "op": 2,
                            "d": {
                                "token": self.token,
                                "capabilities": 16381,
                                "properties": _local_props(),
                                "presence": {"status": "online", "since": 0, "activities": [], "afk": False},
                            },
                        }))
                    elif op == 1:
                        self.ws.send(json.dumps({"op": 1, "d": self.sequence}))
                        last_hb = now
                    elif op == 0:
                        if t == "READY":
                            u = d.get("user") or {}
                            self.user_id = str(u.get("id", ""))
                            self.username = u.get("username", "alt")
                            C.ok("viewer", f"alt account connected ({self.username})")
                            self.ws.send(json.dumps({
                                "op": 4,
                                "d": {"guild_id": self.guild_id, "channel_id": self.channel_id, "self_mute": True, "self_deaf": True, "self_video": False},
                            }))
                            C.ok("viewer", "alt account joined voice channel")
                            if self.stream_key:
                                time.sleep(1.0)
                                self.watch(self.stream_key)
                        elif t == "STREAM_CREATE":
                            key = d.get("stream_key", "")
                            if key and (not self.stream_key or key == self.stream_key):
                                time.sleep(0.5)
                                self.watch(key)
            except Exception:
                pass
            if not self.running:
                break
            time.sleep(3.0)

    def stop(self) -> None:
        self.running = False
        if self.ws and not self.ws.closed:
            try:
                self.ws.send(json.dumps({"op": 4, "d": {"guild_id": self.guild_id, "channel_id": None, "self_mute": True, "self_deaf": True, "self_video": False}}))
            except Exception:
                pass
            try:
                self.ws.close()
            except Exception:
                pass


class GatewayStreamEngine:
    def __init__(self, state: State, session: Session, console: Console) -> None:
        self.state = state
        self.session = session
        self.console = console
        self.ws: MiniWebSocket | None = None
        self.voice_conn: VoiceConnection | None = None
        self.stream_conn: VoiceConnection | None = None
        self.running = False
        self.heartbeat_interval = 41.25
        self.sequence: int | None = None
        self.start_time = 0.0
        self.gateway_session_id = ""
        self.user_id = ""
        self.stream_key = ""
        self.voice_session_id = ""
        self.voice_token = ""
        self.voice_endpoint = ""
        self.voice_connected = False
        self.stream_token = ""
        self.stream_endpoint = ""
        self.rtc_server_id = ""
        self.stream_connected = False
        self.stream_ever_active = False
        self._stream_recreate_attempts = 0
        self._user_left_vc = False
        self._was_already_in_vc = False
        self._rejoining_voice = False
        self.viewer_engine: ViewerEngine | None = None
        self._status_thread: threading.Thread | None = None
        self._ticker_thread: threading.Thread | None = None
        self.guild_id = ""
        self.channel_id = ""
        self.channel_name = ""
        self.detected_guild_id = ""
        self.detected_channel_id = ""
        self.channel_members: set[str] = set()
        self.stream_viewer_ids: set[str] = set()
        self.counted_stream_seconds = 0.0
        self.last_tick_time = 0.0
        self.ready_received = threading.Event()
        self._cached_supplemental_guilds: list[dict] = []

    def get_viewer_count(self) -> int:
        members = set(self.channel_members) | set(self.stream_viewer_ids)
        if self.user_id:
            members.discard(str(self.user_id))
        if self.viewer_engine and self.viewer_engine.running:
            if self.viewer_engine.user_id:
                members.add(str(self.viewer_engine.user_id))
            else:
                return max(len(members), 1)
        return len(members)

    def _stream_ticker(self) -> None:
        self.last_tick_time = time.time()
        while self.running:
            time.sleep(1.0)
            if not self.running:
                break
            now = time.time()
            dt = now - self.last_tick_time
            self.last_tick_time = now
            if self.stream_connected and self.get_viewer_count() > 0:
                self.counted_stream_seconds += dt

    def _lookup_channel_name(self, channel_id: str) -> tuple[str, str]:
        try:
            status, data = _discord_api_get(f"https://discord.com/api/v9/channels/{channel_id}", self.state.token, self.session.super_props)
            if status == 200 and isinstance(data, dict):
                return str(data.get("name", "channel")), str(data.get("guild_id", ""))
        except Exception:
            pass
        return "channel", ""

    def start_stream(self) -> None:
        C = self.console
        C.info("connecting to discord gateway...")
        self.ws = MiniWebSocket(GATEWAY_URL, path="/?v=9&encoding=json")
        try:
            self.ws.connect()
        except Exception as exc:
            C.err("gateway", f"connection failed: {exc}")
            return
        C.ok("gateway", "connected")
        self.running = True
        self.start_time = time.time()
        self.counted_stream_seconds = 0.0
        self.user_id = _user_id_from_token(self.state.token) or ""
        self.stream_ever_active = False
        self._stream_recreate_attempts = 0
        self._user_left_vc = False
        self._was_already_in_vc = False
        self.ready_received.clear()

        threading.Thread(target=self._event_loop, daemon=True).start()
        self.ready_received.wait(timeout=5.0)
        if not self.running:
            return

        target_channel_id = CHANNEL_ID
        target_guild_id = GUILD_ID
        ch_name, api_gid = self._lookup_channel_name(target_channel_id)
        if api_gid:
            target_guild_id = api_gid
        self.channel_name = ch_name
        self.guild_id = target_guild_id
        self.channel_id = target_channel_id

        for g in self._cached_supplemental_guilds:
            if str(g.get("id")) == str(self.guild_id):
                for vs in g.get("voice_states", []):
                    if str(vs.get("channel_id")) == str(self.channel_id):
                        u = str(vs.get("user_id"))
                        if u != str(self.user_id):
                            self.channel_members.add(u)

        if self.state.has_viewer_token:
            C.info("viewer", "launching automated alt viewer account...")
            self.viewer_engine = ViewerEngine(self.state.viewer_token, C)
            self.viewer_engine.start(self.guild_id, self.channel_id)
        else:
            C.warn("viewer", "ALT_TOKEN غير مضبوط في Render Environment! لن يحسب الوقت بدون مشاهد.")

        try:
            self.ws.send(json.dumps({
                "op": 4,
                "d": {"guild_id": self.guild_id, "channel_id": self.channel_id, "self_mute": False, "self_deaf": False, "self_video": False},
            }))
            C.ok("voice", f"joining voice channel #{self.channel_name} ({self.channel_id})")
        except Exception as exc:
            C.err("voice", f"failed to join voice channel: {exc}")
            self._cleanup(self.guild_id)
            return

        threading.Thread(target=self._stream_ticker, daemon=True).start()
        threading.Thread(target=self._status_display, daemon=True).start()

        while self.running:
            time.sleep(0.5)
        self._cleanup(self.guild_id)

    def _force_rejoin_voice(self) -> None:
        if not self.running or not self.ws or self.ws.closed or not self.channel_id:
            return
        self._rejoining_voice = True
        self.stream_connected = False
        self.voice_connected = False
        if self.stream_conn:
            try:
                self.stream_conn.close()
            except Exception:
                pass
            self.stream_conn = None
        if self.voice_conn:
            try:
                self.voice_conn.close()
            except Exception:
                pass
            self.voice_conn = None
        try:
            self.ws.send(json.dumps({"op": 4, "d": {"guild_id": self.guild_id, "channel_id": None, "self_mute": False, "self_deaf": False, "self_video": False}}))
            time.sleep(0.5)
            self.ws.send(json.dumps({"op": 4, "d": {"guild_id": self.guild_id, "channel_id": self.channel_id, "self_mute": False, "self_deaf": False, "self_video": False}}))
            self.console.ok("voice", f"re-joining voice channel #{self.channel_name} ({self.channel_id})")
        except Exception:
            pass

    def _status_display(self) -> None:
        disconnected_ticks = 0
        while self.running:
            time.sleep(10)
            if not self.running:
                break
            if self.voice_conn and (getattr(self.voice_conn, "closed", False) or not self.voice_conn.running or not self.voice_conn.ws or self.voice_conn.ws.closed):
                self.voice_connected = False
            if self.stream_conn and (getattr(self.stream_conn, "closed", False) or not self.stream_conn.running or not self.stream_conn.ws or self.stream_conn.ws.closed):
                self.stream_connected = False
            counted_hours = self.counted_stream_seconds / 3600.0
            timer_str = format_timer(self.counted_stream_seconds)
            viewers = self.get_viewer_count()
            if self.stream_connected:
                disconnected_ticks = 0
                if viewers > 0:
                    lbl = f"{viewers} viewer" if viewers == 1 else f"{viewers} viewers"
                    self.console.live("stream", f"🔴 LIVE ({lbl}) · {timer_str} ({counted_hours:.2f}h) counted")
                else:
                    self.console.live("stream", f"⚠️ LIVE (0 VIEWERS: PAUSED) · {timer_str}")
            elif self.voice_connected:
                disconnected_ticks = 0
                self.console.live("stream", f"⏳ starting stream · {timer_str}")
            else:
                disconnected_ticks += 1
                self.console.live("stream", f"⏳ reconnecting · {timer_str}")
                if disconnected_ticks >= 2:
                    self.console.warn("watchdog", "voice/stream stalled — triggering auto-recovery...")
                    self._force_rejoin_voice()
                    disconnected_ticks = 0
            if self.stream_connected and self.stream_key and self.ws and not self.ws.closed:
                try:
                    self.ws.send(json.dumps({"op": 22, "d": {"stream_key": self.stream_key, "paused": False}}))
                except Exception:
                    pass
                if self.viewer_engine:
                    self.viewer_engine.watch(self.stream_key)

    def _reconnect(self, can_resume: bool = True) -> bool:
        C = self.console
        if not self.running:
            return False
        self.stream_connected = False
        self.voice_connected = False
        for attr in ("stream_conn", "voice_conn"):
            conn = getattr(self, attr)
            if conn:
                try:
                    conn.close()
                except Exception:
                    pass
                setattr(self, attr, None)
        if self.ws:
            try:
                self.ws.close()
            except Exception:
                pass
            self.ws = None
        attempts = 0
        backoff = 3
        while self.running:
            attempts += 1
            C.warn("gateway", f"reconnecting in {backoff}s (attempt {attempts})...")
            for _ in range(backoff * 10):
                if not self.running:
                    return False
                time.sleep(0.1)
            try:
                self.ws = MiniWebSocket(GATEWAY_URL, path="/?v=9&encoding=json")
                self.ws.connect()
                hello_msg = None
                for _ in range(15):
                    m = self.ws.recv(timeout=1.0)
                    if isinstance(m, dict) and m.get("op") == "close" and m.get("code") == 4004:
                        self.running = False
                        return False
                    if m and m.get("op") == 10:
                        hello_msg = m
                        break
                    time.sleep(0.1)
                if not hello_msg:
                    self.ws.close()
                    self.ws = None
                    backoff = min(15, backoff + 2)
                    continue
                self.heartbeat_interval = hello_msg.get("d", {}).get("heartbeat_interval", 41250) / 1000.0
                self.ws.send(json.dumps({"op": 1, "d": self.sequence}))
                resumed = False
                if can_resume and self.gateway_session_id and self.sequence is not None:
                    self.ws.send(json.dumps({"op": 6, "d": {"token": self.state.token, "session_id": self.gateway_session_id, "seq": self.sequence}}))
                    for _ in range(30):
                        res_msg = self.ws.recv(timeout=1.0)
                        if isinstance(res_msg, dict):
                            if res_msg.get("op") == 0 and res_msg.get("t") in ("RESUMED", "READY"):
                                if res_msg.get("t") == "READY":
                                    self._handle_dispatch("READY", res_msg.get("d", {}))
                                resumed = True
                                break
                            elif res_msg.get("op") == 9:
                                break
                        time.sleep(0.1)
                if not resumed:
                    self.ws.send(json.dumps({
                        "op": 2,
                        "d": {
                            "token": self.state.token,
                            "capabilities": 16381,
                            "properties": self.session.props_dict,
                            "presence": {"status": "online", "since": 0, "activities": [], "afk": False},
                        },
                    }))
                    for _ in range(30):
                        test_msg = self.ws.recv(timeout=1.0)
                        if isinstance(test_msg, dict) and test_msg.get("op") == 0 and test_msg.get("t") == "READY":
                            self._handle_dispatch("READY", test_msg.get("d", {}))
                            resumed = True
                            break
                        time.sleep(0.1)
                if not resumed:
                    if self.ws:
                        self.ws.close()
                        self.ws = None
                    backoff = min(15, backoff + 2)
                    continue
                if self.channel_id:
                    self._force_rejoin_voice()
                C.ok("gateway", "gateway reconnected successfully")
                return True
            except Exception as exc:
                C.warn("gateway", f"reconnect failed: {exc}")
                if self.ws:
                    self.ws.close()
                    self.ws = None
                backoff = min(15, backoff + 2)
        return False

    def _event_loop(self) -> None:
        last_hb = time.time()
        while self.running:
            try:
                if not self.ws or self.ws.closed:
                    if not self._reconnect():
                        break
                    last_hb = time.time()
                    continue
                now = time.time()
                if now - last_hb > self.heartbeat_interval:
                    self.ws.send(json.dumps({"op": 1, "d": self.sequence}))
                    last_hb = now
                msg = self.ws.recv(timeout=1.0)
                if not msg:
                    continue
                if isinstance(msg, dict) and msg.get("op") == "close":
                    code = msg.get("code")
                    if code == 4004:
                        self.running = False
                        break
                    if not self._reconnect():
                        break
                    last_hb = time.time()
                    continue
                op = msg.get("op")
                seq = msg.get("s")
                t = msg.get("t")
                d = msg.get("d") or {}
                if seq is not None:
                    self.sequence = seq
                if op == 10:
                    self.heartbeat_interval = d.get("heartbeat_interval", 41250) / 1000.0
                    last_hb = time.time()
                    self.ws.send(json.dumps({"op": 1, "d": self.sequence}))
                    self.ws.send(json.dumps({
                        "op": 2,
                        "d": {
                            "token": self.state.token,
                            "capabilities": 16381,
                            "properties": self.session.props_dict,
                            "presence": {"status": "online", "since": 0, "activities": [], "afk": False},
                        },
                    }))
                elif op == 1:
                    self.ws.send(json.dumps({"op": 1, "d": self.sequence}))
                    last_hb = now
                elif op == 0:
                    if t == "RESUMED":
                        if self.channel_id:
                            self._force_rejoin_voice()
                    else:
                        self._handle_dispatch(t, d)
                elif op == 7:
                    if not self._reconnect(can_resume=True):
                        break
                    last_hb = time.time()
                elif op == 9:
                    if not self._reconnect(can_resume=bool(d)):
                        break
                    last_hb = time.time()
            except Exception:
                if not self.running:
                    break
                if not self._reconnect():
                    break
                last_hb = time.time()

    def _handle_dispatch(self, event_type: str, d: dict) -> None:
        C = self.console
        if event_type == "READY":
            self.gateway_session_id = d.get("session_id", "")
            user_data = d.get("user", {})
            self.user_id = str(user_data.get("id", self.user_id))
            C.ok("auth", f"gateway authenticated ({user_data.get('username', '?')})")
        elif event_type == "READY_SUPPLEMENTAL":
            guilds = d.get("guilds", [])
            self._cached_supplemental_guilds = guilds
            for g in guilds:
                gid = str(g.get("id"))
                for vs in g.get("voice_states", []):
                    vs_uid = str(vs.get("user_id"))
                    vs_cid = str(vs.get("channel_id") or "")
                    if vs_uid == str(self.user_id) and vs_cid:
                        self.detected_guild_id = gid
                        self.detected_channel_id = vs_cid
                        if vs.get("session_id"):
                            self.voice_session_id = vs.get("session_id")
                    elif self.channel_id and vs_cid == str(self.channel_id) and vs_uid != str(self.user_id):
                        self.channel_members.add(vs_uid)
            self.ready_received.set()
        elif event_type == "VOICE_STATE_UPDATE":
            vs_user_id = str(d.get("user_id"))
            vs_channel_id = d.get("channel_id")
            vs_guild_id = str(d.get("guild_id") or "")
            if not self.detected_channel_id and not self.ready_received.is_set():
                if vs_user_id == str(self.user_id) and vs_channel_id:
                    self.detected_channel_id = str(vs_channel_id)
                    self.detected_guild_id = vs_guild_id
            if vs_user_id == str(self.user_id):
                new_session = d.get("session_id", "")
                if new_session:
                    self.voice_session_id = new_session
                if vs_channel_id and str(vs_channel_id) == str(self.channel_id):
                    self._rejoining_voice = False
                elif self.running and not self._rejoining_voice:
                    if vs_channel_id is None or str(vs_channel_id) != str(self.channel_id):
                        C.warn("voice", "تم طرد/نقل الحساب — إعادة الانضمام تلقائياً...")
                        def _auto_rejoin():
                            time.sleep(2.0)
                            if self.running:
                                self._force_rejoin_voice()
                        threading.Thread(target=_auto_rejoin, daemon=True).start()
                C.ok("voice", f"voice state updated (session: {self.voice_session_id[:8]}...)")
            else:
                if self.channel_id:
                    if vs_channel_id and str(vs_channel_id) == str(self.channel_id):
                        was_zero = (self.get_viewer_count() == 0)
                        self.channel_members.add(vs_user_id)
                        if was_zero and self.stream_connected:
                            C.ok("viewer", f"viewer joined ({len(self.channel_members)} present) — accumulation RESUMED")
                    else:
                        if vs_user_id in self.channel_members:
                            self.channel_members.discard(vs_user_id)
        elif event_type == "VOICE_SERVER_UPDATE":
            self._rejoining_voice = False
            token = d.get("token", "")
            endpoint = d.get("endpoint") or ""
            v_guild = d.get("guild_id", self.guild_id)
            if not endpoint or not token:
                return
            if self.voice_connected and self.voice_conn:
                self.voice_conn.close()
                self.voice_connected = False
            self.voice_token = token
            self.voice_endpoint = endpoint
            session_id = self.voice_session_id or self.gateway_session_id
            self.voice_conn = VoiceConnection(
                endpoint=endpoint, server_id=v_guild, user_id=self.user_id, session_id=session_id,
                token=token, console=C, label="voice", is_stream=False, channel_id=self.channel_id,
            )
            if self.voice_conn.connect():
                self.voice_conn.start_heartbeat()
                self.voice_conn.send_speaking(False)
                self.voice_conn.start_silence_pump()
                self.voice_connected = True
                C.ok("voice", f"voice connection established (ssrc={self.voice_conn.ssrc})")
                time.sleep(0.5)
                try:
                    self.ws.send(json.dumps({
                        "op": 18,
                        "d": {"type": "guild", "guild_id": self.guild_id, "channel_id": self.channel_id, "preferred_region": None},
                    }))
                except Exception:
                    pass
            else:
                def _retry_voice():
                    time.sleep(2.0)
                    if self.running and not self.voice_connected:
                        self._force_rejoin_voice()
                threading.Thread(target=_retry_voice, daemon=True).start()
        elif event_type == "STREAM_CREATE":
            self.stream_key = d.get("stream_key", "")
            self.rtc_server_id = d.get("rtc_server_id", "")
            C.ok("stream", f"Go Live created! stream_key: {self.stream_key}")
            self.stream_connected = True
            self.stream_ever_active = True
            self._stream_recreate_attempts = 0
            viewer_ids = d.get("viewer_ids")
            if viewer_ids is not None:
                self.stream_viewer_ids = set(str(u) for u in viewer_ids if str(u) != str(self.user_id))
            if self.ws and not self.ws.closed and self.stream_key:
                try:
                    self.ws.send(json.dumps({"op": 22, "d": {"stream_key": self.stream_key, "paused": False}}))
                except Exception:
                    pass
            if self.viewer_engine and self.stream_key:
                self.viewer_engine.watch(self.stream_key)
        elif event_type == "STREAM_UPDATE":
            viewer_ids = d.get("viewer_ids")
            if viewer_ids is not None:
                self.stream_viewer_ids = set(str(u) for u in viewer_ids if str(u) != str(self.user_id))
        elif event_type == "STREAM_SERVER_UPDATE":
            token = d.get("token", "")
            endpoint = d.get("endpoint") or ""
            s_key = d.get("stream_key") or self.stream_key
            if endpoint and token:
                self.stream_token = token
                self.stream_endpoint = endpoint
                if self.stream_conn:
                    self.stream_conn.close()
                    self.stream_conn = None
                target_server = self.rtc_server_id or d.get("rtc_server_id") or d.get("guild_id") or self.guild_id or self.channel_id
                v_session = self.voice_session_id or self.gateway_session_id
                self.stream_conn = VoiceConnection(
                    endpoint=endpoint, server_id=target_server, user_id=self.user_id, session_id=v_session,
                    token=token, console=C, label="stream_rtc", is_stream=True, stream_key=s_key, channel_id=self.channel_id,
                )

                def _connect_stream():
                    if not self.stream_conn:
                        return
                    if self.stream_conn.connect():
                        self.stream_conn.start_heartbeat()
                        try:
                            v_ssrc = self.stream_conn.video_ssrc
                            r_ssrc = self.stream_conn.rtx_ssrc
                            self.stream_conn.ws.send(json.dumps({
                                "op": 12,
                                "d": {
                                    "audio_ssrc": self.stream_conn.ssrc,
                                    "video_ssrc": v_ssrc,
                                    "rtx_ssrc": r_ssrc,
                                    "streams": [{
                                        "type": "video", "rid": "100", "ssrc": v_ssrc, "rtx_ssrc": r_ssrc,
                                        "active": True, "quality": 100, "max_bitrate": 2500000, "max_framerate": 30,
                                        "max_resolution": {"type": "fixed", "width": 848, "height": 480},
                                    }],
                                },
                            }))
                            self.stream_conn.send_speaking(True)
                        except Exception:
                            pass
                        C.ok("stream_rtc", f"stream media connection active (ssrc={self.stream_conn.ssrc})")
                        video_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "video.mp4")
                        if os.path.exists(video_file) and self.stream_conn.start_media_stream(video_file):
                            pass
                        else:
                            self.stream_conn.start_silence_pump()
                    else:
                        C.warn("stream_rtc", "stream media connection handshake failed")
                threading.Thread(target=_connect_stream, daemon=True).start()
        elif event_type == "STREAM_DELETE":
            self.stream_connected = False
            if self.stream_conn:
                self.stream_conn.close()
                self.stream_conn = None
            if not self.running or not self.voice_connected:
                return
            if self._stream_recreate_attempts < 5:
                self._stream_recreate_attempts += 1
                def _recreate():
                    time.sleep(2.0)
                    if self.running and self.ws and not self.ws.closed and self.voice_connected:
                        try:
                            self.ws.send(json.dumps({
                                "op": 18,
                                "d": {"type": "guild", "guild_id": self.guild_id, "channel_id": self.channel_id, "preferred_region": None},
                            }))
                        except Exception:
                            pass
                threading.Thread(target=_recreate, daemon=True).start()
            else:
                self.running = False

    def _cleanup(self, guild_id: str = "") -> None:
        self.running = False
        target_guild = guild_id or self.guild_id
        if self.ws and not self.ws.closed and self.stream_key:
            try:
                self.ws.send(json.dumps({"op": 19, "d": {"stream_key": self.stream_key}}))
            except Exception:
                pass
        if self.ws and not self.ws.closed and target_guild:
            try:
                self.ws.send(json.dumps({
                    "op": 4,
                    "d": {"guild_id": target_guild, "channel_id": None, "self_mute": False, "self_deaf": False, "self_video": False},
                }))
            except Exception:
                pass
        if self.viewer_engine:
            self.viewer_engine.stop()
            self.viewer_engine = None
        if self.stream_conn:
            self.stream_conn.close()
        if self.voice_conn:
            self.voice_conn.close()
        if self.ws:
            time.sleep(0.3)
            self.ws.close()


class StreamMaximizerApp:
    def __init__(self) -> None:
        self.console = Console()
        self.state = State.load()
        self.session: Session | None = None

    def start(self) -> None:
        C = self.console
        C.info("Starting Discord Stream Engine (24/7 Mode)...")
        if not self.state.has_token:
            C.err("auth", "MAIN_TOKEN غير موجود في Render Environment! أوقف الخدمة وأضفه.")
            time.sleep(15)
            raise RuntimeError("MAIN_TOKEN missing")

        self.session = Session.new()
        try:
            ensure_token(self.state, self.session.super_props)
            C.ok("auth", "token valid · analytics ready")
        except Exception as exc:
            C.err("auth", str(exc))
            raise
        if HAS_CRYPTO:
            C.ok("crypto", "cryptography ready")
        else:
            C.warn("crypto", "cryptography missing! Silence fallback may not send AES packets.")
        C.ok("config", f"Guild: {GUILD_ID} | Channel: {CHANNEL_ID}")
        C.info("تم تشغيل الوضع التلقائي 24/7 بدون قوائم أو إدخال يدوي.")

        while True:
            try:
                engine = GatewayStreamEngine(self.state, self.session, self.console)
                engine.start_stream()
            except Exception as exc:
                C.err("loop", f"crash: {exc}")
            C.warn("loop", "stream stopped/disconnected — restarting in 10 seconds...")
            time.sleep(10)


# ================== سيرفر HTTP لمنع نوم Render ==================
class _HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(f"Streaming 24/7 Alive | Uptime: {int(time.time())}".encode())

    def log_message(self, format, *args):
        pass


def _start_http():
    try:
        srv = HTTPServer(("0.0.0.0", PORT), _HealthHandler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        print(f"🌐 HTTP server listening on 0.0.0.0:{PORT}", flush=True)
    except Exception as e:
        print(f"⚠️ HTTP server error: {e}", flush=True)


if __name__ == "__main__":
    _start_http()
    while True:
        try:
            StreamMaximizerApp().start()
        except KeyboardInterrupt:
            break
        except Exception as exc:
            print(f"❌ Fatal error: {exc} — retrying in 15s...", flush=True)
            time.sleep(15)
