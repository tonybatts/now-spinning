import asyncio
import math
import os
import socket
import struct
import tempfile
import time
from typing import Any, Dict, Optional

from aiohttp import web
from shazamio import Shazam

ALSA_DEVICE = "plughw:2,0"
SAMPLE_RATE = 16000
CHANNELS = 1
CLIP_SECONDS = 8
POLL_INTERVAL_SECONDS = 3
SILENCE_RMS_THRESHOLD = 150.0
MIN_RESCAN_SECONDS = 20
DENON_HOST = os.getenv("DENON_HOST", "")
DENON_PORT = 23
HOST = "0.0.0.0"
PORT = 8080


def compute_rms_s16le(pcm_bytes: bytes) -> float:
    sample_count = len(pcm_bytes) // 2
    if sample_count == 0:
        return 0.0
    samples = struct.unpack(f"<{sample_count}h", pcm_bytes[: sample_count * 2])
    mean_square = sum(s * s for s in samples) / sample_count
    return math.sqrt(mean_square)


def _check_denon_cd_sync(
    host: str = DENON_HOST,
    port: int = DENON_PORT,
    timeout: float = 2.0,
) -> bool:
    power_on = False
    is_cd = False

    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            sock.settimeout(0.35)
            for cmd in (b"PW?\r", b"SI?\r"):
                sock.sendall(cmd)
                deadline = time.monotonic() + 0.9
                buf = b""
                while time.monotonic() < deadline:
                    try:
                        data = sock.recv(512)
                        if not data:
                            break
                        buf += data
                        while b"\r" in buf or b"\n" in buf:
                            raw_line, buf = (
                                buf.replace(b"\r\n", b"\r")
                                .replace(b"\n", b"\r")
                                .split(b"\r", 1)
                            )
                            line = raw_line.decode(errors="ignore").strip()
                            if line == "PWON":
                                power_on = True
                            elif line == "PWSTANDBY":
                                power_on = False
                            elif line.startswith("SI") and not line.startswith("SI?"):
                                is_cd = (line == "SICD")
                    except socket.timeout:
                        continue
    except OSError:
        return False

    return power_on and is_cd


async def is_denon_cd_active(
    host: str = DENON_HOST,
    port: int = DENON_PORT,
) -> bool:
    return await asyncio.to_thread(_check_denon_cd_sync, host, port)


async def record_wav_clip(output_path: str, duration: int = CLIP_SECONDS) -> float:
    cmd = [
        "arecord",
        "-q",
        "-D",
        ALSA_DEVICE,
        "-f",
        "S16_LE",
        "-c",
        str(CHANNELS),
        "-r",
        str(SAMPLE_RATE),
        "-d",
        str(duration),
        "-t",
        "wav",
        output_path,
    ]
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    _, stderr = await proc.communicate()
    if proc.returncode != 0:
        raise RuntimeError(f"arecord failed ({proc.returncode}): {stderr.decode().strip()}")

    with open(output_path, "rb") as f:
        data = f.read()
    # Standard WAV header is 44 bytes; compute RMS over PCM payload
    pcm = data[44:] if len(data) > 44 else b""
    return compute_rms_s16le(pcm)


def parse_shazam_result(result: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    track = result.get("track")
    if not track:
        return None

    title = track.get("title")
    artist = track.get("subtitle")
    if not title and not artist:
        return None

    images = track.get("images") or {}
    cover_url = images.get("coverart") or images.get("background") or ""

    album = ""
    for section in track.get("sections") or []:
        if section.get("type") == "SONG":
            for meta in section.get("metadata") or []:
                if (meta.get("title") or "").lower() == "album":
                    album = meta.get("text") or ""
                    break

    return {
        "playing": True,
        "title": title or "Unknown Track",
        "artist": artist or "Unknown Artist",
        "album": album,
        "cover_url": cover_url,
        "updated_at": int(time.time()),
    }


class NowPlayingService:
    def __init__(self) -> None:
        self.shazam = Shazam()
        self.state: Dict[str, Any] = {
            "playing": False,
            "title": "",
            "artist": "",
            "album": "",
            "cover_url": "",
            "rms": 0.0,
            "updated_at": int(time.time()),
        }
        self._last_lookup_at = 0.0
        self._last_key: Optional[tuple] = None

    async def recognition_loop(self) -> None:
        while True:
            if not await is_denon_cd_active():
                if self.state["playing"]:
                    print("[idle] Denon not on CD/ON -> clearing state")
                self.state["playing"] = False
                self.state["title"] = ""
                self.state["artist"] = ""
                self.state["album"] = ""
                self.state["cover_url"] = ""
                self.state["rms"] = 0.0
                self.state["updated_at"] = int(time.time())
                self._last_key = None
                await asyncio.sleep(10)
                continue

            tmp_fd, tmp_path = tempfile.mkstemp(suffix=".wav", prefix="vinyl_")
            os.close(tmp_fd)
            try:
                rms = await record_wav_clip(tmp_path, CLIP_SECONDS)
                self.state["rms"] = round(rms, 1)

                if rms < SILENCE_RMS_THRESHOLD:
                    if self.state["playing"]:
                        print(f"[idle] RMS {rms:.1f} < {SILENCE_RMS_THRESHOLD} -> clearing state")
                    self.state["playing"] = False
                    self.state["title"] = ""
                    self.state["artist"] = ""
                    self.state["album"] = ""
                    self.state["cover_url"] = ""
                    self._last_key = None
                    await asyncio.sleep(POLL_INTERVAL_SECONDS)
                    continue

                now = time.monotonic()
                if self.state["playing"] and (now - self._last_lookup_at) < MIN_RESCAN_SECONDS:
                    await asyncio.sleep(POLL_INTERVAL_SECONDS)
                    continue

                self._last_lookup_at = now
                raw = await self.shazam.recognize(tmp_path)
                parsed = parse_shazam_result(raw)

                if parsed:
                    key = (parsed["title"], parsed["artist"])
                    self.state.update(parsed)
                    if key != self._last_key:
                        self._last_key = key
                        print(
                            f"[now-playing] {parsed['artist']} — {parsed['title']}"
                            + (f" ({parsed['album']})" if parsed["album"] else "")
                            + f" [RMS {rms:.1f}]"
                        )
                else:
                    print(f"[unmatched] RMS {rms:.1f} — no Shazam match")
            except Exception as exc:
                print(f"[error] {exc}")
            finally:
                if os.path.exists(tmp_path):
                    try:
                        os.remove(tmp_path)
                    except OSError:
                        pass

            await asyncio.sleep(POLL_INTERVAL_SECONDS)


KIOSK_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Vinyl Now Playing</title>
  <style>
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body {
      background: #0b0c0e;
      color: #f3f4f6;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      height: 100vh;
      display: flex;
      align-items: center;
      justify-content: center;
      overflow: hidden;
    }
    .card {
      display: flex;
      align-items: center;
      gap: 48px;
      max-width: 1100px;
      padding: 40px;
    }
    .art {
      width: 340px;
      height: 340px;
      border-radius: 16px;
      background: #17191e;
      object-fit: cover;
      box-shadow: 0 24px 60px rgba(0, 0, 0, 0.65);
      flex-shrink: 0;
    }
    .art-placeholder {
      width: 340px;
      height: 340px;
      border-radius: 16px;
      background: #17191e;
      border: 1px solid #262a33;
      display: flex;
      align-items: center;
      justify-content: center;
      color: #6b7280;
      font-size: 1.1rem;
      letter-spacing: 0.08em;
      text-transform: uppercase;
      flex-shrink: 0;
    }
    .label {
      font-size: 0.9rem;
      letter-spacing: 0.16em;
      text-transform: uppercase;
      color: #9ca3af;
      margin-bottom: 12px;
    }
    .title {
      font-size: 3rem;
      font-weight: 700;
      line-height: 1.15;
      margin-bottom: 14px;
    }
    .artist {
      font-size: 1.8rem;
      color: #d1d5db;
      margin-bottom: 10px;
    }
    .album {
      font-size: 1.25rem;
      color: #9ca3af;
    }
    .idle {
      text-align: center;
      color: #6b7280;
    }
    .idle h1 {
      font-size: 2.2rem;
      font-weight: 500;
      letter-spacing: 0.12em;
      text-transform: uppercase;
      margin-bottom: 10px;
    }
    .idle p {
      font-size: 1.1rem;
      color: #4b5563;
    }
  </style>
</head>
<body>
  <div id="app" class="idle">
    <h1>Turntable Idle</h1>
    <p>Waiting for vinyl playback...</p>
  </div>
  <script>
    async function refresh() {
      try {
        const res = await fetch("/api/now-playing", { cache: "no-store" });
        const data = await res.json();
        const app = document.getElementById("app");
        if (!data.playing) {
          app.className = "idle";
          app.innerHTML = '<h1>Turntable Idle</h1><p>Waiting for vinyl playback...</p>';
          return;
        }
        app.className = "card";
        const artHtml = data.cover_url
          ? `<img class="art" src="${data.cover_url}" alt="Cover Art" />`
          : `<div class="art-placeholder">Vinyl</div>`;
        const albumHtml = data.album ? `<div class="album">${escapeHtml(data.album)}</div>` : "";
        app.innerHTML = `
          ${artHtml}
          <div>
            <div class="label">Now Playing</div>
            <div class="title">${escapeHtml(data.title)}</div>
            <div class="artist">${escapeHtml(data.artist)}</div>
            ${albumHtml}
          </div>
        `;
      } catch (_) {}
    }
    function escapeHtml(str) {
      return String(str || "")
        .replace(/&/g, '\x26amp;')
        .replace(/</g, '\x26lt;')
        .replace(/>/g, '\x26gt;')
        .replace(/"/g, '\x26quot;');
    }
    refresh();
    setInterval(refresh, 2500);
  </script>
</body>
</html>
"""


async def handle_index(request: web.Request) -> web.Response:
    return web.Response(text=KIOSK_HTML, content_type="text/html")


async def handle_now_playing(request: web.Request) -> web.Response:
    service: NowPlayingService = request.app["service"]
    return web.json_response(service.state)


async def start_background_tasks(app: web.Application) -> None:
    service: NowPlayingService = app["service"]
    app["recognition_task"] = asyncio.create_task(service.recognition_loop())


async def cleanup_background_tasks(app: web.Application) -> None:
    task = app.get("recognition_task")
    if task:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


def create_app() -> web.Application:
    app = web.Application()
    app["service"] = NowPlayingService()
    app.router.add_get("/", handle_index)
    app.router.add_get("/api/now-playing", handle_now_playing)
    app.on_startup.append(start_background_tasks)
    app.on_cleanup.append(cleanup_background_tasks)
    return app


if __name__ == "__main__":
    print(f"Starting Vinyl Now Playing on http://127.0.0.1:{PORT} (device={ALSA_DEVICE}, rms>={SILENCE_RMS_THRESHOLD})")
    web.run_app(create_app(), host=HOST, port=PORT, print=None)
