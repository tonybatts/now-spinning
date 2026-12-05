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
                                is_cd = line == "SICD"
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
            "cd_active": False,
            "title": "",
            "artist": "",
            "album": "",
            "cover_url": "",
            "rms": 0.0,
            "threshold": SILENCE_RMS_THRESHOLD,
            "updated_at": int(time.time()),
        }
        self._last_lookup_at = 0.0
        self._last_key: Optional[tuple] = None

    async def recognition_loop(self) -> None:
        while True:
            cd_active = await is_denon_cd_active()
            self.state["cd_active"] = cd_active
            self.state["threshold"] = SILENCE_RMS_THRESHOLD

            if not cd_active:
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
                self.state["updated_at"] = int(time.time())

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
    :root {
      --bg-base: #0b0c0e;
      --bg-glow: rgba(99, 102, 241, 0.22);
      --accent: #a5b4fc;
      --border-tint: rgba(255, 255, 255, 0.12);
    }
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body {
      background:
        radial-gradient(circle at 22% 50%, var(--bg-glow), transparent 58%),
        var(--bg-base);
      color: #f3f4f6;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      min-height: 100dvh;
      display: flex;
      align-items: center;
      justify-content: center;
      overflow-x: hidden;
      padding: 24px;
      transition: background 1.2s ease;
    }
    .card {
      display: flex;
      align-items: center;
      gap: 48px;
      max-width: 1100px;
      width: 100%;
      padding: 40px;
      border-radius: 24px;
      background: rgba(17, 19, 24, 0.68);
      border: 1px solid var(--border-tint);
      backdrop-filter: blur(12px);
      transition: border-color 1.2s ease;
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
    .meta {
      min-width: 0;
    }
    .label {
      font-size: 0.9rem;
      letter-spacing: 0.16em;
      text-transform: uppercase;
      color: var(--accent);
      margin-bottom: 12px;
      transition: color 1.2s ease;
    }
    .title {
      font-size: 3rem;
      font-weight: 700;
      line-height: 1.15;
      margin-bottom: 14px;
      word-wrap: break-word;
    }
    .artist {
      font-size: 1.8rem;
      color: #e5e7eb;
      margin-bottom: 10px;
      word-wrap: break-word;
    }
    .album {
      font-size: 1.25rem;
      color: #9ca3af;
      word-wrap: break-word;
    }
    .idle {
      text-align: center;
      color: #6b7280;
      padding: 16px;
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

    @media (max-width: 768px) {
      body {
        padding: 16px;
      }
      .card {
        flex-direction: column;
        text-align: center;
        gap: 24px;
        padding: 24px 20px;
        border-radius: 20px;
      }
      .art,
      .art-placeholder {
        width: min(64vw, 240px);
        height: min(64vw, 240px);
        border-radius: 14px;
      }
      .label {
        font-size: 0.78rem;
        letter-spacing: 0.14em;
        margin-bottom: 8px;
      }
      .title {
        font-size: 1.75rem;
        margin-bottom: 8px;
      }
      .artist {
        font-size: 1.15rem;
        margin-bottom: 6px;
      }
      .album {
        font-size: 0.95rem;
      }
      .idle h1 {
        font-size: 1.5rem;
      }
      .idle p {
        font-size: 0.95rem;
      }
    }
  </style>
</head>
<body>
  <div id="app" class="idle">
    <h1>Turntable Idle</h1>
    <p>Waiting for vinyl playback...</p>
  </div>
  <script>
    let currentCoverUrl = "";

    function resetTheme() {
      const root = document.documentElement;
      root.style.setProperty("--bg-glow", "rgba(99, 102, 241, 0.22)");
      root.style.setProperty("--accent", "#a5b4fc");
      root.style.setProperty("--border-tint", "rgba(255, 255, 255, 0.12)");
    }

    function applyPaletteFromImage(url) {
      if (!url) {
        currentCoverUrl = "";
        resetTheme();
        return;
      }
      if (url === currentCoverUrl) return;
      currentCoverUrl = url;

      const img = new Image();
      img.crossOrigin = "anonymous";
      img.onload = () => {
        try {
          const canvas = document.createElement("canvas");
          const size = 48;
          canvas.width = size;
          canvas.height = size;
          const ctx = canvas.getContext("2d");
          ctx.drawImage(img, 0, 0, size, size);
          const data = ctx.getImageData(0, 0, size, size).data;

          let rSum = 0, gSum = 0, bSum = 0, count = 0;
          let best = { r: 165, g: 180, b: 252, score: -1 };

          for (let i = 0; i < data.length; i += 4) {
            const r = data[i], g = data[i + 1], b = data[i + 2], a = data[i + 3];
            if (a < 128) continue;
            rSum += r; gSum += g; bSum += b; count++;

            const maxC = Math.max(r, g, b);
            const minC = Math.min(r, g, b);
            const sat = maxC === 0 ? 0 : (maxC - minC) / maxC;
            const lum = (0.299 * r + 0.587 * g + 0.114 * b) / 255;
            const score = sat * (lum > 0.18 && lum < 0.92 ? 1.2 : 0.4);
            if (score > best.score) {
              best = { r, g, b, score };
            }
          }

          if (count > 0) {
            const avgR = Math.round(rSum / count);
            const avgG = Math.round(gSum / count);
            const avgB = Math.round(bSum / count);
            const root = document.documentElement;
            root.style.setProperty("--bg-glow", `rgba(${avgR}, ${avgG}, ${avgB}, 0.36)`);
            root.style.setProperty("--accent", `rgb(${best.r}, ${best.g}, ${best.b})`);
            root.style.setProperty("--border-tint", `rgba(${best.r}, ${best.g}, ${best.b}, 0.32)`);
          }
        } catch (_) {
          resetTheme();
        }
      };
      img.onerror = () => resetTheme();
      img.src = url;
    }

    async function refresh() {
      try {
        const res = await fetch("/api/now-playing", { cache: "no-store" });
        const data = await res.json();
        const app = document.getElementById("app");
        if (!data.playing) {
          app.className = "idle";
          app.innerHTML = '<h1>Turntable Idle</h1><p>Waiting for vinyl playback...</p>';
          applyPaletteFromImage("");
          return;
        }
        app.className = "card";
        const artHtml = data.cover_url
          ? `<img class="art" src="${escapeHtml(data.cover_url)}" alt="Cover Art" />`
          : `<div class="art-placeholder">Vinyl</div>`;
        const albumHtml = data.album ? `<div class="album">${escapeHtml(data.album)}</div>` : "";
        app.innerHTML = `
          ${artHtml}
          <div class="meta">
            <div class="label">Now Playing</div>
            <div class="title">${escapeHtml(data.title)}</div>
            <div class="artist">${escapeHtml(data.artist)}</div>
            ${albumHtml}
          </div>
        `;
        applyPaletteFromImage(data.cover_url || "");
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

METER_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover" />
  <meta name="apple-mobile-web-app-capable" content="yes" />
  <meta name="apple-mobile-web-app-status-bar-style" content="black-translucent" />
  <title>Vinyl Level Meter</title>
  <style>
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body {
      background: #0b0c0e;
      color: #f3f4f6;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      height: 100dvh;
      overflow: hidden;
      overscroll-behavior: none;
      padding:
        calc(14px + env(safe-area-inset-top))
        calc(16px + env(safe-area-inset-right))
        calc(14px + env(safe-area-inset-bottom))
        calc(16px + env(safe-area-inset-left));
      display: flex;
      justify-content: center;
    }
    .wrap {
      width: 100%;
      max-width: 480px;
      height: 100%;
      display: flex;
      flex-direction: column;
      justify-content: space-between;
      gap: 10px;
    }
    .panel {
      background: #14171d;
      border: 1px solid #242934;
      border-radius: 16px;
      padding: 14px 16px;
    }
    .meter-panel {
      flex: 1 1 auto;
      display: flex;
      flex-direction: column;
      justify-content: center;
      min-height: 0;
    }
    .eyebrow {
      font-size: 0.72rem;
      letter-spacing: 0.14em;
      text-transform: uppercase;
      color: #9ca3af;
      margin-bottom: 4px;
    }
    .rms-readout {
      font-size: 2.25rem;
      font-weight: 700;
      line-height: 1.05;
      font-variant-numeric: tabular-nums;
    }
    .meta-row {
      display: flex;
      justify-content: space-between;
      gap: 8px;
      font-size: 0.85rem;
      color: #9ca3af;
      margin-top: 8px;
      font-variant-numeric: tabular-nums;
    }
    .bar-track {
      position: relative;
      height: 20px;
      background: #0b0c0e;
      border-radius: 999px;
      overflow: hidden;
      border: 1px solid #262b36;
      margin-top: 12px;
    }
    .bar-fill {
      height: 100%;
      width: 0%;
      background: #34d399;
      transition: width 0.25s ease, background 0.25s ease;
    }
    .bar-fill.below {
      background: #60a5fa;
    }
    .thresh-line {
      position: absolute;
      top: 0;
      bottom: 0;
      width: 2px;
      background: #fbbf24;
    }
    .status-grid {
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 10px;
    }
    .kv-label {
      font-size: 0.72rem;
      text-transform: uppercase;
      letter-spacing: 0.1em;
      color: #9ca3af;
      margin-bottom: 4px;
    }
    .kv-val {
      font-size: 1rem;
      font-weight: 600;
      line-height: 1.25;
      font-variant-numeric: tabular-nums;
    }
    .kv-val.open { color: #34d399; }
    .kv-val.muted { color: #fbbf24; }
    .kv-val.closed { color: #9ca3af; }
    .kv-sub {
      color: #9ca3af;
      font-size: 0.78rem;
      margin-top: 3px;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }
    .track-title {
      font-size: 1.05rem;
      font-weight: 700;
      margin-bottom: 2px;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }
    .track-sub {
      color: #9ca3af;
      font-size: 0.85rem;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }
    a.back-link {
      color: #93c5fd;
      text-decoration: none;
      font-size: 0.85rem;
      align-self: flex-start;
    }
  </style>
</head>
<body>
  <div class="wrap">
    <div class="panel meter-panel">
      <div class="eyebrow">Live Input RMS</div>
      <div class="rms-readout" id="rmsVal">0.0</div>
      <div class="bar-track">
        <div class="bar-fill below" id="rmsBar"></div>
        <div class="thresh-line" id="threshMarker" title="Silence Threshold"></div>
      </div>
      <div class="meta-row">
        <span id="gateState">Below threshold</span>
        <span id="threshLabel">Threshold: 150.0</span>
      </div>
    </div>

    <div class="status-grid">
      <div class="panel">
        <div class="kv-label">Audio Gate State</div>
        <div class="kv-val" id="audioGateTile">--</div>
        <div class="kv-sub" id="audioGateSub">Checking signal...</div>
      </div>
      <div class="panel">
        <div class="kv-label">Threshold Delta</div>
        <div class="kv-val" id="deltaVal">--</div>
        <div class="kv-sub" id="deltaSub">vs. silence floor</div>
      </div>
    </div>

    <div class="status-grid">
      <div class="panel">
        <div class="kv-label">Denon Input</div>
        <div class="kv-val" id="denonStatus">Checking...</div>
      </div>
      <div class="panel">
        <div class="kv-label">Last Update</div>
        <div class="kv-val" id="updatedAt">--:--:--</div>
      </div>
    </div>

    <div class="panel">
      <div class="eyebrow">Current Match</div>
      <div class="track-title" id="trackTitle">No active track</div>
      <div class="track-sub" id="trackSub">Waiting for audio above threshold</div>
    </div>

    <a class="back-link" href="/">Open main kiosk display</a>
  </div>

  <script>
    const SCALE_MAX = 1500.0;

    function updateGateDiagnostics(rms, thresh, cdActive) {
      const gateEl = document.getElementById("audioGateTile");
      const gateSubEl = document.getElementById("audioGateSub");
      const deltaEl = document.getElementById("deltaVal");
      const deltaSubEl = document.getElementById("deltaSub");

      gateEl.classList.remove("open", "muted", "closed");

      const diff = rms - thresh;
      const sign = diff >= 0 ? "+" : "";
      deltaEl.textContent = `${sign}${diff.toFixed(1)}`;
      deltaSubEl.textContent = diff >= 0 ? "Above threshold" : "Below threshold";

      if (!cdActive) {
        gateEl.textContent = "Gate Closed";
        gateEl.classList.add("closed");
        gateSubEl.textContent = "Denon input inactive";
        return;
      }

      if (rms >= thresh) {
        gateEl.textContent = "Audio Gated Open";
        gateEl.classList.add("open");
        gateSubEl.textContent = "Capturing / recognizing";
      } else {
        gateEl.textContent = "Below Threshold";
        gateEl.classList.add("muted");
        gateSubEl.textContent = "Silence / noise floor";
      }
    }

    async function pollMeter() {
      try {
        const res = await fetch("/api/now-playing", { cache: "no-store" });
        const d = await res.json();
        const rms = Number(d.rms || 0);
        const thresh = Number(d.threshold || 150);
        const above = rms >= thresh;
        const cdActive = Boolean(d.cd_active);

        document.getElementById("rmsVal").textContent = rms.toFixed(1);
        const pct = Math.min(100, Math.max(0, (rms / SCALE_MAX) * 100));
        const bar = document.getElementById("rmsBar");
        bar.style.width = pct + "%";
        bar.className = above ? "bar-fill" : "bar-fill below";

        const threshPct = Math.min(98, Math.max(2, (thresh / SCALE_MAX) * 100));
        document.getElementById("threshMarker").style.left = threshPct + "%";
        document.getElementById("threshLabel").textContent = "Threshold: " + thresh.toFixed(1);
        document.getElementById("gateState").textContent = above ? "Above threshold (active)" : "Below threshold (idle)";

        updateGateDiagnostics(rms, thresh, cdActive);

        document.getElementById("denonStatus").textContent = cdActive ? "CD / Active" : "Standby / Other";
        if (d.updated_at) {
          document.getElementById("updatedAt").textContent = new Date(d.updated_at * 1000).toLocaleTimeString();
        }

        if (d.playing && d.title) {
          document.getElementById("trackTitle").textContent = d.title;
          document.getElementById("trackSub").textContent = d.artist + (d.album ? " — " + d.album : "");
        } else {
          document.getElementById("trackTitle").textContent = "No active track";
          document.getElementById("trackSub").textContent = "Waiting for audio above threshold";
        }
      } catch (_) {}
    }

    pollMeter();
    setInterval(pollMeter, 1000);
  </script>
</body>
</html>
"""


async def handle_index(request: web.Request) -> web.Response:
    return web.Response(text=KIOSK_HTML, content_type="text/html")


async def handle_meter(request: web.Request) -> web.Response:
    return web.Response(text=METER_HTML, content_type="text/html")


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
    app.router.add_get("/meter", handle_meter)
    app.router.add_get("/api/now-playing", handle_now_playing)
    app.on_startup.append(start_background_tasks)
    app.on_cleanup.append(cleanup_background_tasks)
    return app


if __name__ == "__main__":
    print(f"Starting Vinyl Now Playing on http://{HOST}:{PORT} (device={ALSA_DEVICE}, rms>={SILENCE_RMS_THRESHOLD})")
    web.run_app(create_app(), host=HOST, port=PORT, print=None)