import asyncio
from collections import deque
import io
import math
import os
import re
import struct
import time
from typing import Any, Deque, Dict, List, Optional, Tuple
import wave

from aiohttp import ClientSession, ClientTimeout, web
from shazamio import Shazam

ALSA_DEVICE = os.getenv("VINYL_ALSA_DEVICE", "plughw:2,0")
SAMPLE_RATE = int(os.getenv("VINYL_SAMPLE_RATE", "16000"))
CHANNELS = int(os.getenv("VINYL_CHANNELS", "1"))
CHUNK_MS = int(os.getenv("VINYL_CHUNK_MS", "250"))

CLIP_SECONDS = float(os.getenv("VINYL_CLIP_SECONDS", "6.0"))
RMS_THRESHOLD = float(os.getenv("VINYL_RMS_THRESHOLD", "150.0"))
START_HOLD_SECONDS = float(os.getenv("VINYL_START_HOLD_SECONDS", "0.5"))
IDLE_HOLD_SECONDS = float(os.getenv("VINYL_IDLE_HOLD_SECONDS", "15.0"))

RETRY_UNMATCHED_SECONDS = float(os.getenv("VINYL_RETRY_UNMATCHED_SECONDS", "4.0"))
RESCAN_MATCHED_SECONDS = float(os.getenv("VINYL_RESCAN_MATCHED_SECONDS", "10.0"))
TRACK_GAP_DIP_SECONDS = float(os.getenv("VINYL_TRACK_GAP_DIP_SECONDS", "1.2"))
TRACK_GAP_MIN_SPACING = float(os.getenv("VINYL_TRACK_GAP_MIN_SPACING", "6.0"))

LRCLIB_USER_AGENT = os.getenv(
    "VINYL_LYRICS_USER_AGENT", "VinylPlayer/1.0 (https://github.com/tonybatts/vinyl-player)"
)

HOST = os.getenv("VINYL_HOST", "0.0.0.0")
PORT = int(os.getenv("VINYL_PORT", "8080"))

LRC_TAG_RE = re.compile(r"^\[(\d{2}):(\d{2}(?:\.\d{1,3})?)\]\s*(.*)$")


def compute_rms_s16le(pcm_bytes: bytes) -> float:
    sample_count = len(pcm_bytes) // 2
    if sample_count == 0:
        return 0.0
    samples = struct.unpack(f"<{sample_count}h", pcm_bytes[: sample_count * 2])
    mean_square = sum(s * s for s in samples) / sample_count
    return math.sqrt(mean_square)


def pcm_to_wav_bytes(
    pcm_bytes: bytes, sample_rate: int = SAMPLE_RATE, channels: int = CHANNELS
) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)  # S16_LE = 2 bytes per sample
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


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


def extract_lyrics_lines(payload: Dict[str, Any]) -> List[str]:
    synced = payload.get("syncedLyrics")
    if isinstance(synced, str) and synced.strip():
        lines: List[str] = []
        for raw_line in synced.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            match = LRC_TAG_RE.match(line)
            if match:
                text = match.group(3).strip()
                if text:
                    lines.append(text)
            elif not line.startswith("["):
                lines.append(line)
        if lines:
            return lines

    plain = payload.get("plainLyrics")
    if isinstance(plain, str) and plain.strip():
        return [ln.strip() for ln in plain.splitlines() if ln.strip()]

    return []


async def fetch_lyrics_lines(title: str, artist: str, album: str = "") -> List[str]:
    if not title or not artist:
        return []

    headers = {"User-Agent": LRCLIB_USER_AGENT}
    timeout = ClientTimeout(total=6.0)

    async with ClientSession(headers=headers, timeout=timeout) as session:
        params: Dict[str, str] = {"track_name": title, "artist_name": artist}
        if album:
            params["album_name"] = album

        try:
            async with session.get("https://lrclib.net/api/get", params=params) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    lines = extract_lyrics_lines(data)
                    if lines:
                        return lines
        except Exception:
            pass

        try:
            async with session.get(
                "https://lrclib.net/api/search",
                params={"track_name": title, "artist_name": artist},
            ) as resp:
                if resp.status == 200:
                    results = await resp.json()
                    if isinstance(results, list):
                        for item in results:
                            if isinstance(item, dict):
                                lines = extract_lyrics_lines(item)
                                if lines:
                                    return lines
        except Exception:
            pass

    return []


class NowPlayingService:
    def __init__(self) -> None:
        self.shazam = Shazam()
        self.state: Dict[str, Any] = {
            "playing": False,
            "gate_state": "below_threshold",
            "title": "",
            "artist": "",
            "album": "",
            "cover_url": "",
            "lyrics": [],
            "rms": 0.0,
            "threshold": RMS_THRESHOLD,
            "updated_at": int(time.time()),
        }
        max_chunks = max(1, int(math.ceil((CLIP_SECONDS * 1000.0) / CHUNK_MS)))
        self._ring_buffer: Deque[bytes] = deque(maxlen=max_chunks)
        self._proc: Optional[asyncio.subprocess.Process] = None
        self._recognize_task: Optional[asyncio.Task] = None
        self._lyrics_task: Optional[asyncio.Task] = None
        self._lyrics_cache: Dict[Tuple[str, str], List[str]] = {}

        self._above_since: Optional[float] = None
        self._below_since: Optional[float] = None
        self._last_lookup_at: float = 0.0
        self._backoff_until: float = 0.0
        self._has_match: bool = False
        self._saw_track_gap: bool = False
        self._last_key: Optional[Tuple[str, str]] = None

    def _set_idle(self, rms: float, reason: str) -> None:
        if self.state["playing"]:
            print(f"[idle] {reason} (RMS {rms:.1f}) -> clearing state")
        self.state["playing"] = False
        self.state["gate_state"] = "below_threshold"
        self.state["title"] = ""
        self.state["artist"] = ""
        self.state["album"] = ""
        self.state["cover_url"] = ""
        self.state["lyrics"] = []
        self.state["rms"] = round(rms, 1)
        self.state["threshold"] = RMS_THRESHOLD
        self.state["updated_at"] = int(time.time())
        self._has_match = False
        self._saw_track_gap = False
        self._last_key = None
        self._last_lookup_at = 0.0

    async def _load_lyrics_for_track(
        self, key: Tuple[str, str], title: str, artist: str, album: str
    ) -> None:
        if key in self._lyrics_cache:
            if self._last_key == key and self.state["playing"]:
                self.state["lyrics"] = self._lyrics_cache[key]
            return

        lines = await fetch_lyrics_lines(title, artist, album)
        self._lyrics_cache[key] = lines
        if self._last_key == key and self.state["playing"]:
            self.state["lyrics"] = lines
            self.state["updated_at"] = int(time.time())
            if lines:
                print(f"[lyrics] loaded {len(lines)} lines for {artist} — {title}")
            else:
                print(f"[lyrics] no lyrics found for {artist} — {title}")

    async def _start_arecord(self) -> asyncio.StreamReader:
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
            "-t",
            "raw",
        ]
        self._proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        assert self._proc.stdout is not None
        return self._proc.stdout

    async def _stop_arecord(self) -> None:
        if self._proc and self._proc.returncode is None:
            self._proc.terminate()
            try:
                await asyncio.wait_for(self._proc.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                self._proc.kill()
        self._proc = None

    async def _recognize_from_buffer(self, wav_bytes: bytes, rms_snapshot: float) -> None:
        try:
            raw = await self.shazam.recognize(wav_bytes)
            if not self.state["playing"]:
                return

            parsed = parse_shazam_result(raw)
            if parsed:
                parsed["rms"] = round(rms_snapshot, 1)
                parsed["threshold"] = RMS_THRESHOLD
                parsed["gate_state"] = "active"
                key = (parsed["title"], parsed["artist"])
                track_changed = key != self._last_key
                self._last_key = key
                if track_changed:
                    parsed["lyrics"] = self._lyrics_cache.get(key, [])
                self.state.update(parsed)
                self._has_match = True
                if track_changed:
                    print(
                        f"[now-playing] {parsed['artist']} — {parsed['title']}"
                        + (f" ({parsed['album']})" if parsed["album"] else "")
                        + f" [RMS {rms_snapshot:.1f}]"
                    )
                    if key not in self._lyrics_cache and (
                        self._lyrics_task is None or self._lyrics_task.done()
                    ):
                        self._lyrics_task = asyncio.create_task(
                            self._load_lyrics_for_track(
                                key,
                                parsed["title"],
                                parsed["artist"],
                                parsed["album"],
                            )
                        )
            else:
                self.state["updated_at"] = int(time.time())
                print(f"[unmatched] RMS {rms_snapshot:.1f} — no Shazam match yet")
        except Exception as exc:
            msg = str(exc)
            if "429" in msg:
                self._backoff_until = time.monotonic() + 45.0
                print("[shazam] HTTP 429 rate limit — backing off 45s")
            else:
                print(f"[error] Shazam lookup failed: {exc}")

    def _trigger_recognition(self, now: float, rms: float) -> None:
        if self._recognize_task and not self._recognize_task.done():
            return
        if len(self._ring_buffer) < max(2, self._ring_buffer.maxlen // 2):
            return

        pcm_snapshot = b"".join(self._ring_buffer)
        wav_bytes = pcm_to_wav_bytes(pcm_snapshot)
        self._last_lookup_at = now
        self._saw_track_gap = False
        self._recognize_task = asyncio.create_task(
            self._recognize_from_buffer(wav_bytes, rms)
        )

    async def recognition_loop(self) -> None:
        bytes_per_frame = 2 * CHANNELS
        chunk_frames = max(1, int(SAMPLE_RATE * (CHUNK_MS / 1000.0)))
        chunk_bytes = chunk_frames * bytes_per_frame

        while True:
            try:
                stdout = await self._start_arecord()
                self._ring_buffer.clear()
                self.state["threshold"] = RMS_THRESHOLD
                print(
                    f"[audio] streaming {ALSA_DEVICE} ({SAMPLE_RATE}Hz, {CHANNELS}ch, {CHUNK_MS}ms chunks)"
                )

                while True:
                    chunk = await stdout.readexactly(chunk_bytes)
                    self._ring_buffer.append(chunk)
                    now = time.monotonic()
                    rms = compute_rms_s16le(chunk)
                    self.state["rms"] = round(rms, 1)
                    self.state["threshold"] = RMS_THRESHOLD

                    if rms >= RMS_THRESHOLD:
                        if self._above_since is None:
                            self._above_since = now
                        self._below_since = None

                        if not self.state["playing"]:
                            held_for = now - self._above_since
                            if held_for >= START_HOLD_SECONDS:
                                self.state["playing"] = True
                                self.state["gate_state"] = "active"
                                self.state["updated_at"] = int(time.time())
                                print(
                                    f"[playing] RMS {rms:.1f} >= {RMS_THRESHOLD} for {START_HOLD_SECONDS:.1f}s"
                                )
                                if now >= self._backoff_until:
                                    self._trigger_recognition(now, rms)
                            else:
                                self.state["gate_state"] = "start_hold"
                        else:
                            self.state["gate_state"] = "active"
                            if now >= self._backoff_until:
                                elapsed = now - self._last_lookup_at
                                interval = (
                                    RESCAN_MATCHED_SECONDS
                                    if self._has_match
                                    else RETRY_UNMATCHED_SECONDS
                                )
                                if (
                                    self._last_lookup_at == 0.0
                                    or elapsed >= interval
                                    or (
                                        self._saw_track_gap
                                        and elapsed >= TRACK_GAP_MIN_SPACING
                                    )
                                ):
                                    self._trigger_recognition(now, rms)
                    else:
                        if self._below_since is None:
                            self._below_since = now
                        self._above_since = None

                        if self.state["playing"]:
                            elapsed_below = now - self._below_since
                            self.state["gate_state"] = "idle_hold"
                            if elapsed_below >= TRACK_GAP_DIP_SECONDS:
                                self._saw_track_gap = True
                            if elapsed_below >= IDLE_HOLD_SECONDS:
                                self._set_idle(
                                    rms, f"RMS < {RMS_THRESHOLD} for {elapsed_below:.1f}s"
                                )
                        else:
                            self.state["gate_state"] = "below_threshold"
                            self.state["updated_at"] = int(time.time())

            except asyncio.CancelledError:
                raise
            except asyncio.IncompleteReadError:
                print("[audio] ALSA capture stream ended; reconnecting...")
            except Exception as exc:
                print(f"[error] Audio stream error: {exc}")
            finally:
                await self._stop_arecord()

            await asyncio.sleep(1.5)


KIOSK_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover" />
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
      overscroll-behavior: none;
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
      gap: 10px;
    }
    .panel {
      background: #14171d;
      border: 1px solid #242934;
      border-radius: 16px;
      padding: 14px 16px;
    }
    .meter-panel {
      flex: 0 0 auto;
    }
    .eyebrow {
      font-size: 0.72rem;
      letter-spacing: 0.14em;
      text-transform: uppercase;
      color: #9ca3af;
      margin-bottom: 4px;
    }
    .rms-readout {
      font-size: 2.2rem;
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
      transition: width 0.2s ease, background 0.2s ease;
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
      flex: 0 0 auto;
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
    .match-panel {
      flex: 1 1 auto;
      min-height: 0;
      display: flex;
      flex-direction: column;
      gap: 12px;
    }
    .match-top {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 8px;
      flex: 0 0 auto;
    }
    .seg-toggle {
      display: inline-flex;
      background: #0b0c0e;
      border: 1px solid #262b36;
      border-radius: 10px;
      padding: 2px;
    }
    .seg-btn {
      border: none;
      background: transparent;
      color: #9ca3af;
      font-size: 0.74rem;
      font-weight: 600;
      padding: 4px 10px;
      border-radius: 8px;
      cursor: pointer;
    }
    .seg-btn.active {
      background: #1f2937;
      color: #f3f4f6;
    }
    .match-art-row {
      display: flex;
      flex-direction: column;
      justify-content: center;
      align-items: flex-start;
      gap: 12px;
      min-height: 0;
      flex: 1 1 auto;
    }
    .match-art-row.idle {
      flex-direction: row;
      justify-content: flex-start;
      align-items: center;
      gap: 14px;
    }
    .meter-art,
    .meter-art-placeholder {
      border-radius: 12px;
      flex-shrink: 0;
    }
    .meter-art {
      width: min(100%, 168px);
      max-height: 100%;
      aspect-ratio: 1 / 1;
      object-fit: cover;
      background: #17191e;
      display: none;
      box-shadow: 0 8px 24px rgba(0, 0, 0, 0.35);
    }
    .meter-art.visible {
      display: block;
    }
    .meter-art-placeholder {
      width: 68px;
      height: 68px;
      background: #0b0c0e;
      border: 1px solid #262b36;
      display: flex;
      align-items: center;
      justify-content: center;
      color: #6b7280;
      font-size: 0.7rem;
      letter-spacing: 0.08em;
      text-transform: uppercase;
    }
    .match-meta {
      min-width: 0;
      width: 100%;
      flex: 0 1 auto;
    }
    .match-art-row.idle .match-meta {
      flex: 1 1 auto;
    }
    .track-title {
      font-size: 1.22rem;
      font-weight: 700;
      line-height: 1.22;
      margin-bottom: 3px;
      display: -webkit-box;
      -webkit-line-clamp: 2;
      -webkit-box-orient: vertical;
      overflow: hidden;
    }
    .track-sub {
      color: #9ca3af;
      font-size: 0.9rem;
      line-height: 1.32;
      display: -webkit-box;
      -webkit-line-clamp: 2;
      -webkit-box-orient: vertical;
      overflow: hidden;
    }
    .match-art-row.idle .track-title {
      font-size: 1.08rem;
      -webkit-line-clamp: 1;
    }
    .match-art-row.idle .track-sub {
      font-size: 0.85rem;
      -webkit-line-clamp: 1;
    }
    .meter-lyrics-box {
      flex: 1 1 auto;
      min-height: 0;
      overflow-y: auto;
      -webkit-overflow-scrolling: touch;
      overscroll-behavior: contain;
      padding-right: 4px;
      display: none;
      flex-direction: column;
      gap: 6px;
    }
    .meter-lyrics-box.visible {
      display: flex;
    }
    .meter-lyrics-line {
      font-size: 0.92rem;
      line-height: 1.38;
      color: #e5e7eb;
    }
    .meter-lyrics-empty {
      font-size: 0.85rem;
      color: #9ca3af;
    }
    a.back-link {
      color: #93c5fd;
      text-decoration: none;
      font-size: 0.85rem;
      align-self: flex-start;
      flex: 0 0 auto;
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
        <div class="kv-label">Playback Gate</div>
        <div class="kv-val" id="playbackStatus">Idle</div>
      </div>
      <div class="panel">
        <div class="kv-label">Last Update</div>
        <div class="kv-val" id="updatedAt">--:--:--</div>
      </div>
    </div>

    <div class="panel match-panel">
      <div class="match-top">
        <div class="eyebrow" style="margin-bottom: 0;">Current Match</div>
        <div class="seg-toggle" role="group" aria-label="Bottom card mode">
          <button id="btnArtMode" class="seg-btn active" type="button">Art</button>
          <button id="btnLyricsMode" class="seg-btn" type="button">Lyrics</button>
        </div>
      </div>

      <div id="matchArtView" class="match-art-row idle">
        <img id="meterArt" class="meter-art" alt="Cover Art" />
        <div id="meterArtPlaceholder" class="meter-art-placeholder">Vinyl</div>
        <div class="match-meta">
          <div class="track-title" id="trackTitle">No active track</div>
          <div class="track-sub" id="trackSub">Waiting for audio above threshold</div>
        </div>
      </div>

      <div id="matchLyricsView" class="meter-lyrics-box"></div>
    </div>

    <a class="back-link" href="/">Open main kiosk display</a>
  </div>

  <script>
    const SCALE_MAX = 1500.0;
    let bottomMode = "art";
    let lastLyricsSignature = "";

    function setBottomMode(mode) {
      bottomMode = mode === "lyrics" ? "lyrics" : "art";
      const isLyrics = bottomMode === "lyrics";
      document.getElementById("btnArtMode").classList.toggle("active", !isLyrics);
      document.getElementById("btnLyricsMode").classList.toggle("active", isLyrics);
      document.getElementById("matchArtView").style.display = isLyrics ? "none" : (document.getElementById("matchArtView").classList.contains("idle") ? "flex" : "flex");
      document.getElementById("matchLyricsView").classList.toggle("visible", isLyrics);
    }

    function escapeHtml(str) {
      return String(str || "")
        .replace(/&/g, '\x26amp;')
        .replace(/</g, '\x26lt;')
        .replace(/>/g, '\x26gt;')
        .replace(/"/g, '\x26quot;');
    }

    function updateMeterArt(coverUrl, playing) {
      const rowEl = document.getElementById("matchArtView");
      const artEl = document.getElementById("meterArt");
      const placeholderEl = document.getElementById("meterArtPlaceholder");
      const hasArt = Boolean(playing && coverUrl);

      rowEl.classList.toggle("idle", !hasArt);

      if (hasArt) {
        if (artEl.getAttribute("src") !== coverUrl) {
          artEl.setAttribute("src", coverUrl);
        }
        artEl.classList.add("visible");
        placeholderEl.style.display = "none";
      } else {
        artEl.removeAttribute("src");
        artEl.classList.remove("visible");
        placeholderEl.style.display = "flex";
      }
    }

    function updateMeterLyrics(d, playing) {
      const box = document.getElementById("matchLyricsView");
      const lines = playing && Array.isArray(d.lyrics) ? d.lyrics : [];
      const sig = playing ? `${d.title || ""}|${d.artist || ""}|${lines.length}` : "idle";
      if (sig === lastLyricsSignature) return;
      lastLyricsSignature = sig;

      if (!playing || !d.title) {
        box.innerHTML = `<div class="meter-lyrics-empty">No active track — lyrics appear once vinyl is matched.</div>`;
        return;
      }
      if (!lines.length) {
        box.innerHTML = `<div class="meter-lyrics-empty">No lyrics available for ${escapeHtml(d.title)}.</div>`;
        return;
      }
      box.innerHTML = lines
        .map((ln) => `<div class="meter-lyrics-line">${escapeHtml(ln)}</div>`)
        .join("");
      box.scrollTop = 0;
    }

    function updateGateDiagnostics(rms, thresh, playing, gateState) {
      const gateEl = document.getElementById("audioGateTile");
      const gateSubEl = document.getElementById("audioGateSub");
      const deltaEl = document.getElementById("deltaVal");
      const deltaSubEl = document.getElementById("deltaSub");

      gateEl.classList.remove("open", "muted", "closed");

      const diff = rms - thresh;
      const sign = diff >= 0 ? "+" : "";
      deltaEl.textContent = `${sign}${diff.toFixed(1)}`;
      deltaSubEl.textContent = diff >= 0 ? "Above threshold" : "Below threshold";

      if (gateState === "active" || playing) {
        gateEl.textContent = "Audio Gated Open";
        gateEl.classList.add("open");
        gateSubEl.textContent = rms >= thresh ? "Streaming / recognizing" : "Idle hold countdown";
      } else if (gateState === "start_hold" || rms >= thresh) {
        gateEl.textContent = "Start Hold";
        gateEl.classList.add("muted");
        gateSubEl.textContent = "Confirming signal above floor";
      } else {
        gateEl.textContent = "Below Threshold";
        gateEl.classList.add("closed");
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
        const playing = Boolean(d.playing);
        const gateState = d.gate_state || (playing ? "active" : (above ? "start_hold" : "below_threshold"));

        document.getElementById("rmsVal").textContent = rms.toFixed(1);
        const pct = Math.min(100, Math.max(0, (rms / SCALE_MAX) * 100));
        const bar = document.getElementById("rmsBar");
        bar.style.width = pct + "%";
        bar.className = above ? "bar-fill" : "bar-fill below";

        const threshPct = Math.min(98, Math.max(2, (thresh / SCALE_MAX) * 100));
        document.getElementById("threshMarker").style.left = threshPct + "%";
        document.getElementById("threshLabel").textContent = "Threshold: " + thresh.toFixed(1);
        document.getElementById("gateState").textContent = above ? "Above threshold (signal)" : "Below threshold (quiet)";

        updateGateDiagnostics(rms, thresh, playing, gateState);

        document.getElementById("playbackStatus").textContent = playing ? "Active" : "Idle";
        if (d.updated_at) {
          document.getElementById("updatedAt").textContent = new Date(d.updated_at * 1000).toLocaleTimeString();
        }

        updateMeterArt(d.cover_url || "", playing);
        updateMeterLyrics(d, playing);

        if (playing && d.title) {
          document.getElementById("trackTitle").textContent = d.title;
          document.getElementById("trackSub").textContent = d.artist + (d.album ? " — " + d.album : "");
        } else {
          document.getElementById("trackTitle").textContent = "No active track";
          document.getElementById("trackSub").textContent = "Waiting for audio above threshold";
        }
      } catch (_) {}
    }

    document.getElementById("btnArtMode").addEventListener("click", () => setBottomMode("art"));
    document.getElementById("btnLyricsMode").addEventListener("click", () => setBottomMode("lyrics"));
    pollMeter();
    setInterval(pollMeter, 500);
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
    await app["service"]._stop_arecord()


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
    print(
        f"Starting Vinyl Now Playing on http://127.0.0.1:{PORT} "
        f"(device={ALSA_DEVICE}, rms>={RMS_THRESHOLD}, start_hold={START_HOLD_SECONDS}s, idle_hold={IDLE_HOLD_SECONDS}s)"
    )
    web.run_app(create_app(), host=HOST, port=PORT, print=None)