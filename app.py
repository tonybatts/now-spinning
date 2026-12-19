from array import array
import asyncio
from collections import deque
import io
import logging
import math
import os
from pathlib import Path
import re
import time
from typing import Any, Deque, Dict, List, Optional, Set, Tuple
import wave

from aiohttp import ClientSession, ClientTimeout, web
from aiohttp_retry import ExponentialRetry
from shazamio import Shazam
from shazamio.client import HTTPClient

try:
    from shazamio.exceptions import RateLimited as ShazamRateLimited
except ImportError:
    ShazamRateLimited = None  # type: ignore[assignment,misc]

# Detailed Shazam HTTP request and retry diagnostics.
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)

shazam_request_logger = logging.getLogger("shazamio.request")
shazam_request_logger.setLevel(logging.WARNING)

shazam_logger = logging.getLogger("shazamio")
shazam_logger.setLevel(logging.WARNING)

# ALSA capture configuration (16 kHz mono S16_LE works well for speech/music fingerprinting
# while keeping per-chunk CPU cost low on ARMv7).
ALSA_DEVICE = os.getenv("VINYL_ALSA_DEVICE", "plughw:2,0")
SAMPLE_RATE = int(os.getenv("VINYL_SAMPLE_RATE", "16000"))
CHANNELS = int(os.getenv("VINYL_CHANNELS", "1"))
CHUNK_MS = int(os.getenv("VINYL_CHUNK_MS", "250"))

# Turntable playback gating thresholds and hold timers.
CLIP_SECONDS = float(os.getenv("VINYL_CLIP_SECONDS", "4.5"))
RMS_THRESHOLD = float(os.getenv("VINYL_RMS_THRESHOLD", "500.0"))
START_HOLD_SECONDS = float(os.getenv("VINYL_START_HOLD_SECONDS", "0.5"))
IDLE_HOLD_SECONDS = float(os.getenv("VINYL_IDLE_HOLD_SECONDS", "15.0"))

# Recognition cadence and inter-track dip detection.
RETRY_UNMATCHED_SECONDS = float(os.getenv("VINYL_RETRY_UNMATCHED_SECONDS", "8.0"))
RESCAN_MATCHED_SECONDS = float(os.getenv("VINYL_RESCAN_MATCHED_SECONDS", "15.0"))
TRACK_GAP_DIP_SECONDS = float(os.getenv("VINYL_TRACK_GAP_DIP_SECONDS", "1.2"))
TRACK_GAP_MIN_SPACING = float(os.getenv("VINYL_TRACK_GAP_MIN_SPACING", "6.0"))
RATE_LIMIT_BACKOFF_SECONDS = float(
    os.getenv("VINYL_RATE_LIMIT_BACKOFF_SECONDS", "45.0")
)

LRCLIB_USER_AGENT = os.getenv(
    "VINYL_LYRICS_USER_AGENT",
    "NowSpinning/1.0 (https://github.com/tonybatts/now-spinning)",
)

DEV_MODE = os.getenv("VINYL_DEV_MODE", "").lower() in {"1", "true", "yes", "on"}
HOST = os.getenv("VINYL_HOST", "0.0.0.0")
PORT = int(os.getenv("VINYL_PORT", "8080"))

BASE_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = BASE_DIR / "templates"
STATIC_DIR = BASE_DIR / "static"

# Matches LRC timestamp prefixes like "[01:23.45] Lyric text".
LRC_TAG_RE = re.compile(r"^\[(\d{2}):(\d{2}(?:\.\d{1,3})?)\]\s*(.*)$")


def load_template(filename: str, replacements: Optional[Dict[str, str]] = None) -> str:
    """Load an HTML template from TEMPLATES_DIR and apply optional string replacements."""
    html = (TEMPLATES_DIR / filename).read_text(encoding="utf-8")
    if replacements:
        for placeholder, value in replacements.items():
            html = html.replace(placeholder, value)
    return html


def analyze_pcm_s16le(pcm_bytes: bytes) -> Tuple[float, int, int]:
    """Compute (rms, peak_sample, clipped_sample_count) for S16_LE PCM."""
    usable_bytes = len(pcm_bytes) - (len(pcm_bytes) % 2)
    sample_count = usable_bytes // 2
    if sample_count == 0:
        return 0.0, 0, 0

    samples = array("h")
    samples.frombytes(pcm_bytes[:usable_bytes])
    if samples.itemsize != 2:
        return 0.0, 0, 0

    sum_squares = 0
    peak_amplitude = 0
    clipped_samples = 0

    for sample in samples:
        sum_squares += sample * sample

        abs_sample = -sample if sample < 0 else sample
        if abs_sample > peak_amplitude:
            peak_amplitude = abs_sample

        if sample <= -32768 or sample >= 32767:
            clipped_samples += 1

    rms = math.sqrt(sum_squares / sample_count)
    return rms, peak_amplitude, clipped_samples


def pcm_to_wav_bytes(
    pcm_bytes: bytes, sample_rate: int = SAMPLE_RATE, channels: int = CHANNELS
) -> bytes:
    """Wrap raw S16_LE PCM bytes in an in-memory WAV container for Shazam recognition."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)  # S16_LE = 2 bytes per sample
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


def parse_shazam_result(result: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Extract normalized track metadata from a Shazam response payload."""
    if not isinstance(result, dict):
        return None

    track = result.get("track")
    if not isinstance(track, dict):
        return None

    # Shazam payloads expose artist in 'subtitle' and album inside a 'SONG' metadata section.
    title = track.get("title")
    artist = track.get("subtitle")
    if not title and not artist:
        return None

    images = track.get("images") or {}
    if not isinstance(images, dict):
        images = {}

    cover_url = images.get("coverart") or images.get("background") or ""

    album = ""
    sections = track.get("sections") or []
    if isinstance(sections, list):
        for section in sections:
            if not isinstance(section, dict):
                continue

            if section.get("type") == "SONG":
                metadata = section.get("metadata") or []
                if not isinstance(metadata, list):
                    continue

                for meta in metadata:
                    if not isinstance(meta, dict):
                        continue

                    if (meta.get("title") or "").lower() == "album":
                        album = meta.get("text") or ""
                        break

                if album:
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
    """Extract clean lyric lines from LRCLIB synced or plain lyrics fields."""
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
    """Fetch lyrics from LRCLIB via exact lookup first, falling back to search."""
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
    """Manages ALSA audio capture, RMS gating, Shazam recognition, and lyrics lookups."""

    def __init__(self) -> None:
        # Limit ShazamIO HTTP retries to prevent excessively long lookups.
        retry_options = ExponentialRetry(
            attempts=2,
            start_timeout=0.5,
            max_timeout=2.0,
            factor=2.0,
            statuses={500, 502, 503, 504},
            retry_all_server_errors=False,
        )

        if DEV_MODE:
            self.shazam = None
        else:
            http_client = HTTPClient(retry_options=retry_options)
            self.shazam = Shazam(http_client=http_client)

        self._recognition_count = 0
        self.state: Dict[str, Any] = {
            "playing": False,
            "gate_state": "below_threshold",
            "title": "",
            "artist": "",
            "album": "",
            "cover_url": "",
            "lyrics": [],
            "rms": 0.0,
            "peak": 0,
            "clipped": False,
            "peak_percent": 0.0,
            "clipped_samples_5s": 0,
            "clipping_detected": False,
            "clipping_window_seconds": 5,
            "threshold": RMS_THRESHOLD,
            "updated_at": int(time.time()),
            "shazam_status": "waiting",
            "shazam_last_attempt": None,
            "shazam_last_match": None,
            "shazam_consecutive_unmatched": 0,
            "shazam_last_result": None,
            "shazam_history": [],
        }

        max_chunks = max(1, int(math.ceil((CLIP_SECONDS * 1000.0) / CHUNK_MS)))
        self._ring_buffer: Deque[bytes] = deque(maxlen=max_chunks)
        audio_window_chunks = max(
            1,
            int(math.ceil(5000 / CHUNK_MS)),
        )
        self._audio_metrics: Deque[Tuple[int, int]] = deque(maxlen=audio_window_chunks)
        self._arecord_proc: Optional[asyncio.subprocess.Process] = None
        self._stderr_drain_task: Optional[asyncio.Task] = None
        self._recognize_task: Optional[asyncio.Task] = None
        self._background_tasks: Set[asyncio.Task] = set()
        self._lyrics_cache: Dict[Tuple[str, str], List[str]] = {}

        # Hold timers avoid false starts on brief clicks and avoid dropping to idle
        # during quiet passages or short inter-track pauses.
        self._above_threshold_since: Optional[float] = None
        self._below_threshold_since: Optional[float] = None
        self._last_recognition_at: float = 0.0
        self._backoff_until: float = 0.0
        self._has_match: bool = False
        self._had_track_gap: bool = False
        self._last_track_key: Optional[Tuple[str, str]] = None

    def _spawn_task(self, coro: Any) -> asyncio.Task:
        """Schedule a background task and track it so shutdown can cancel cleanly."""
        task = asyncio.create_task(coro)
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)
        return task

    def snapshot_state(self) -> Dict[str, Any]:
        """Return a safe copy of state for JSON output."""

        snapshot = dict(self.state)
        snapshot["lyrics"] = list(self.state.get("lyrics") or [])

        snapshot["shazam_history"] = [
            dict(item) for item in self.state.get("shazam_history", [])
        ]

        last_result = self.state.get("shazam_last_result")
        snapshot["shazam_last_result"] = dict(last_result) if last_result else None

        return snapshot

    def _record_shazam_result(
        self,
        status: str,
        duration_ms: int,
        title: str = "",
        artist: str = "",
        error: str = "",
    ) -> None:
        """Record a completed Shazam attempt for the meter diagnostics."""

        now = int(time.time())

        result = {
            "timestamp": now,
            "status": status,
            "duration_ms": duration_ms,
            "title": title,
            "artist": artist,
            "error": error[:160] if error else "",
        }

        self.state["shazam_status"] = status
        self.state["shazam_last_result"] = result

        if status == "matched":
            self.state["shazam_last_match"] = now
            self.state["shazam_consecutive_unmatched"] = 0

        elif status == "unmatched":
            self.state["shazam_consecutive_unmatched"] += 1

        history = self.state["shazam_history"]
        history.insert(0, result)
        del history[10:]

    def _clear_track_metadata(self) -> None:
        """Reset matched track fields without changing the playback gate state."""
        self.state["title"] = ""
        self.state["artist"] = ""
        self.state["album"] = ""
        self.state["cover_url"] = ""
        self.state["lyrics"] = []
        self._has_match = False
        self._last_track_key = None

    def _set_idle(self, rms: float, reason: str) -> None:
        """Transition playback back to idle and clear active track metadata."""
        if self.state["playing"]:
            print(f"[idle] {reason} (RMS {rms:.1f}) -> clearing state")
        self.state["playing"] = False
        self.state["gate_state"] = "below_threshold"
        self._clear_track_metadata()
        self.state["rms"] = round(rms, 1)
        self.state["threshold"] = RMS_THRESHOLD
        self.state["updated_at"] = int(time.time())
        self._had_track_gap = False
        self._last_recognition_at = 0.0
        self.state["shazam_status"] = "waiting"

    async def _drain_stderr(self, stream: asyncio.StreamReader) -> None:
        """Drain arecord stderr continuously so ALSA messages don't stall pipe buffers."""
        try:
            while True:
                line = await stream.readline()
                if not line:
                    break
                text = line.decode("utf-8", errors="replace").strip()
                if text:
                    print(f"[arecord] {text}")
        except asyncio.CancelledError:
            pass
        except Exception:
            pass

    async def _load_lyrics_for_track(
        self, track_key: Tuple[str, str], title: str, artist: str, album: str
    ) -> None:
        """Populate state['lyrics'] from cache or LRCLIB if the track is still active."""
        if track_key in self._lyrics_cache:
            if self._last_track_key == track_key and self.state["playing"]:
                self.state["lyrics"] = list(self._lyrics_cache[track_key])
                self.state["updated_at"] = int(time.time())
            return

        lines = await fetch_lyrics_lines(title, artist, album)
        self._lyrics_cache[track_key] = lines
        if self._last_track_key == track_key and self.state["playing"]:
            self.state["lyrics"] = list(lines)
            self.state["updated_at"] = int(time.time())
            if lines:
                print(f"[lyrics] loaded {len(lines)} lines for {artist} — {title}")
            else:
                print(f"[lyrics] no lyrics found for {artist} — {title}")

    async def _start_arecord(self) -> asyncio.StreamReader:
        """Launch the arecord subprocess and return its raw PCM stdout stream."""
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
        self._arecord_proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        assert self._arecord_proc.stdout is not None
        if self._arecord_proc.stderr is not None:
            self._stderr_drain_task = asyncio.create_task(
                self._drain_stderr(self._arecord_proc.stderr)
            )
        return self._arecord_proc.stdout

    async def _stop_arecord(self) -> None:
        """Stop arecord gracefully, falling back to SIGKILL if it does not exit promptly."""
        if self._stderr_drain_task and not self._stderr_drain_task.done():
            self._stderr_drain_task.cancel()
            try:
                await self._stderr_drain_task
            except asyncio.CancelledError:
                pass
        self._stderr_drain_task = None

        if self._arecord_proc and self._arecord_proc.returncode is None:
            self._arecord_proc.terminate()
            try:
                await asyncio.wait_for(self._arecord_proc.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                self._arecord_proc.kill()
                await self._arecord_proc.wait()
        self._arecord_proc = None

    async def close(self) -> None:
        """Cancel background tasks, stop audio capture, and close any Shazam HTTP session."""
        tasks: List[asyncio.Task] = []
        if self._recognize_task is not None and not self._recognize_task.done():
            tasks.append(self._recognize_task)
        for task in self._background_tasks:
            if not task.done():
                tasks.append(task)

        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

        self._recognize_task = None
        self._background_tasks.clear()

        await self._stop_arecord()

        # shazamio has changed internal HTTP client attribute names across versions,
        # so probe common attributes and close any async client cleanly on shutdown.
        for attr in (
            "session",
            "_session",
            "client",
            "_client",
            "http_client",
            "_http_client",
        ):
            client_obj = getattr(self.shazam, attr, None)
            if (
                client_obj is not None
                and hasattr(client_obj, "close")
                and callable(client_obj.close)
            ):
                try:
                    maybe_coro = client_obj.close()
                    if asyncio.iscoroutine(maybe_coro):
                        await maybe_coro
                except Exception:
                    pass

    async def _recognize_from_buffer(
        self, wav_bytes: bytes, rms_snapshot: float, had_gap: bool
    ) -> None:
        """Run Shazam recognition with detailed diagnostic logging."""
        self._recognition_count += 1
        attempt_id = self._recognition_count
        started_at = time.monotonic()

        wav_size_kb = len(wav_bytes) / 1024
        audio_seconds = max(0, len(wav_bytes) - 44) / (SAMPLE_RATE * CHANNELS * 2)

        print(
            f"[shazam-request] #{attempt_id} START "
            f"| audio={audio_seconds:.2f}s "
            f"| wav={wav_size_kb:.1f}KB "
            f"| RMS={rms_snapshot:.1f} "
            f"| had_gap={had_gap}"
        )

        try:
            raw = await self.shazam.recognize(wav_bytes)

            elapsed_s = time.monotonic() - started_at

            if not self.state["playing"]:
                print(
                    f"[shazam-response] #{attempt_id} "
                    f"discarded: playback stopped "
                    f"({elapsed_s:.1f}s)"
                )
                return

            if isinstance(raw, dict):
                print(
                    f"[shazam-response] #{attempt_id} "
                    f"received after {elapsed_s:.2f}s "
                    f"| response_keys={list(raw.keys())}"
                )
            else:
                print(
                    f"[shazam-response] #{attempt_id} "
                    f"unexpected response type={type(raw).__name__} "
                    f"after {elapsed_s:.2f}s"
                )

            parsed = parse_shazam_result(raw)

            if parsed:
                parsed["rms"] = round(rms_snapshot, 1)
                parsed["threshold"] = RMS_THRESHOLD
                parsed["gate_state"] = "active"

                track_key = (parsed["title"], parsed["artist"])
                track_changed = track_key != self._last_track_key

                self._last_track_key = track_key
                parsed["lyrics"] = list(self._lyrics_cache.get(track_key, []))

                self.state.update(parsed)
                self._has_match = True

                self._record_shazam_result(
                    status="matched",
                    duration_ms=int(elapsed_s * 1000),
                    title=parsed["title"],
                    artist=parsed["artist"],
                )

                print(
                    f"[shazam-match] #{attempt_id} "
                    f"{parsed['artist']} — {parsed['title']} "
                    f"| response_time={elapsed_s:.2f}s "
                    f"| RMS={rms_snapshot:.1f}"
                )

                if track_changed:
                    print(
                        f"[now-playing] {parsed['artist']} — "
                        f"{parsed['title']}"
                        + (f" ({parsed['album']})" if parsed["album"] else "")
                        + f" [RMS {rms_snapshot:.1f}, "
                        f"{elapsed_s:.1f}s]"
                    )

                    if track_key not in self._lyrics_cache:
                        self._spawn_task(
                            self._load_lyrics_for_track(
                                track_key,
                                parsed["title"],
                                parsed["artist"],
                                parsed["album"],
                            )
                        )

            else:
                if had_gap and self._has_match:
                    self._clear_track_metadata()

                self.state["updated_at"] = int(time.time())

                self._record_shazam_result(
                    status="unmatched",
                    duration_ms=int(elapsed_s * 1000),
                )

                print(
                    f"[shazam-unmatched] #{attempt_id} "
                    f"no track found "
                    f"| response_time={elapsed_s:.2f}s "
                    f"| RMS={rms_snapshot:.1f} "
                    f"| response_type={type(raw).__name__}"
                )

                if isinstance(raw, dict):
                    track = raw.get("track")
                    if track is None:
                        print(
                            f"[shazam-unmatched] #{attempt_id} "
                            f"response contained no track field"
                        )

        except asyncio.CancelledError:
            print(f"[shazam-cancelled] #{attempt_id}")
            raise

        except Exception as exc:
            elapsed_s = time.monotonic() - started_at

            if self.state["playing"]:
                self._record_shazam_result(
                    status="error",
                    duration_ms=int(elapsed_s * 1000),
                    error=f"{type(exc).__name__}: {exc}",
                )

            print(
                f"[shazam-error] #{attempt_id} "
                f"after {elapsed_s:.2f}s "
                f"| type={type(exc).__name__} "
                f"| error={exc!r}"
            )

            msg = str(exc)
            is_rate_limited = (
                (ShazamRateLimited is not None and isinstance(exc, ShazamRateLimited))
                or type(exc).__name__ == "RateLimited"
                or "429" in msg
                or "rate limit" in msg.lower()
            )

            if is_rate_limited:
                self._backoff_until = time.monotonic() + RATE_LIMIT_BACKOFF_SECONDS
                print(
                    f"[shazam] rate limited ({elapsed_s:.1f}s) — backing off {RATE_LIMIT_BACKOFF_SECONDS:.0f}s"
                )

            elif "timeout" in msg.lower():
                print(f"[shazam-timeout] #{attempt_id} request timed out")

        finally:
            total_elapsed = time.monotonic() - started_at

            print(f"[shazam-finished] #{attempt_id} total_time={total_elapsed:.2f}s")

            self._last_recognition_at = time.monotonic()

    def _trigger_recognition(self, now: float, rms: float) -> None:
        """Queue a recognition task from the current ring buffer if no lookup is active."""
        # Single-flight guard: skip if a Shazam request is already in flight so
        # slow network calls or ARMv7 CPU spikes do not queue overlapping lookups.
        if self._recognize_task is not None and not self._recognize_task.done():
            return
        # Wait for at least half a clip window so newly started playback has enough audio.
        if len(self._ring_buffer) < max(2, self._ring_buffer.maxlen // 2):
            return

        pcm_snapshot = b"".join(self._ring_buffer)
        wav_bytes = pcm_to_wav_bytes(pcm_snapshot)
        had_gap = self._had_track_gap
        self._had_track_gap = False
        task = asyncio.create_task(self._recognize_from_buffer(wav_bytes, rms, had_gap))
        self._recognize_task = task

        self.state["shazam_status"] = "recognizing"
        self.state["shazam_last_attempt"] = int(time.time())

        task.add_done_callback(
            lambda t: (
                setattr(self, "_recognize_task", None)
                if self._recognize_task is t
                else None
            )
        )

    async def simulation_loop(self) -> None:
        """Cycle through sample tracks for local UI development."""
        tracks = [
            (
                "Dreams",
                "Fleetwood Mac",
                "Rumours",
                "https://images.unsplash.com/photo-1511379938547-c1f69419868d?auto=format&fit=crop&w=900&q=85",
            ),
            (
                "Time",
                "Pink Floyd",
                "The Dark Side of the Moon",
                "https://images.unsplash.com/photo-1470225620780-dba8ba36b745?auto=format&fit=crop&w=900&q=85",
            ),
            (
                "Come Together",
                "The Beatles",
                "Abbey Road",
                "https://images.unsplash.com/photo-1493225457124-a3eb161ffa5f?auto=format&fit=crop&w=900&q=85",
            ),
        ]
        lyrics = [
            "Sample lyric line one",
            "Sample lyric line two",
            "Sample lyric line three",
            "Local development mode — simulated lyrics",
        ]
        print("[dev] simulation enabled; ALSA and Shazam are disabled")
        index = 0
        while True:
            # Brief idle period lets the kiosk's idle screen be tested.
            self._set_idle(0.0, "development simulation idle")
            self.state.update(
                {
                    "peak": 0,
                    "peak_percent": 0.0,
                    "clipped": False,
                    "clipped_samples_5s": 0,
                    "clipping_detected": False,
                    "threshold": RMS_THRESHOLD,
                }
            )
            await asyncio.sleep(6)

            title, artist, album, cover_url = tracks[index % len(tracks)]
            index += 1
            now = int(time.time())
            self.state.update(
                {
                    "playing": True,
                    "gate_state": "active",
                    "title": title,
                    "artist": artist,
                    "album": album,
                    "cover_url": cover_url,
                    "lyrics": list(lyrics),
                    "rms": round(RMS_THRESHOLD * 1.8, 1),
                    "peak": 8200 + (index * 1300) % 12000,
                    "peak_percent": round(
                        (8200 + (index * 1300) % 12000) / 32768 * 100, 1
                    ),
                    "clipped": False,
                    "clipped_samples_5s": 0,
                    "clipping_detected": False,
                    "threshold": RMS_THRESHOLD,
                    "updated_at": now,
                }
            )
            self.state["shazam_last_attempt"] = now
            self._record_shazam_result(
                "matched",
                420,
                title=title,
                artist=artist,
            )
            self._has_match = True
            self._last_track_key = (title, artist)
            await asyncio.sleep(18)

    async def recognition_loop(self) -> None:
        """Continuously read PCM chunks, evaluate RMS gating, and schedule lookups."""
        bytes_per_frame = 2 * CHANNELS
        chunk_frames = max(1, int(SAMPLE_RATE * (CHUNK_MS / 1000.0)))
        chunk_bytes = chunk_frames * bytes_per_frame

        while True:
            try:
                stdout = await self._start_arecord()
                self._ring_buffer.clear()
                self._audio_metrics.clear()

                # Reset audio diagnostics after reconnect so the meter doesn't
                # temporarily display stale values from the previous stream.
                self.state["peak"] = 0
                self.state["peak_percent"] = 0.0
                self.state["clipped"] = False
                self.state["clipped_samples_5s"] = 0
                self.state["clipping_detected"] = False
                self.state["rms"] = 0.0

                self.state["threshold"] = RMS_THRESHOLD
                print(
                    f"[audio] streaming {ALSA_DEVICE} ({SAMPLE_RATE}Hz, {CHANNELS}ch, {CHUNK_MS}ms chunks)"
                )

                while True:
                    # Blocks for one full chunk (~250ms by default); ALSA capture stalls
                    # or buffer overruns show up as delayed chunks or IncompleteReadError.
                    chunk = await stdout.readexactly(chunk_bytes)
                    self._ring_buffer.append(chunk)
                    now = time.monotonic()

                    rms, peak, clipped_samples = analyze_pcm_s16le(chunk)

                    self._audio_metrics.append((peak, clipped_samples))

                    rolling_clipped_samples = sum(
                        item[1] for item in self._audio_metrics
                    )

                    self.state["rms"] = round(rms, 1)

                    # Peak for the latest 250ms chunk.
                    self.state["peak"] = peak
                    self.state["peak_percent"] = round(
                        (peak / 32768.0) * 100.0,
                        1,
                    )

                    # Preserve the existing instantaneous clipping field.
                    self.state["clipped"] = clipped_samples > 0

                    # Rolling five-second clipping diagnostics.
                    self.state["clipped_samples_5s"] = rolling_clipped_samples
                    self.state["clipping_detected"] = rolling_clipped_samples > 0

                    self.state["threshold"] = RMS_THRESHOLD

                    if rms >= RMS_THRESHOLD:
                        if self._above_threshold_since is None:
                            self._above_threshold_since = now
                        self._below_threshold_since = None

                        if not self.state["playing"]:
                            held_for = now - self._above_threshold_since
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
                                elapsed = now - self._last_recognition_at
                                interval = (
                                    RESCAN_MATCHED_SECONDS
                                    if self._has_match
                                    else RETRY_UNMATCHED_SECONDS
                                )
                                if (
                                    self._last_recognition_at == 0.0
                                    or elapsed >= interval
                                    or (
                                        self._had_track_gap
                                        and elapsed >= TRACK_GAP_MIN_SPACING
                                    )
                                ):
                                    self._trigger_recognition(now, rms)
                    else:
                        if self._below_threshold_since is None:
                            self._below_threshold_since = now
                        self._above_threshold_since = None

                        if self.state["playing"]:
                            elapsed_below = now - self._below_threshold_since
                            self.state["gate_state"] = "idle_hold"
                            if elapsed_below >= TRACK_GAP_DIP_SECONDS:
                                self._had_track_gap = True
                            if elapsed_below >= IDLE_HOLD_SECONDS:
                                self._set_idle(
                                    rms,
                                    f"RMS < {RMS_THRESHOLD} for {elapsed_below:.1f}s",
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

            # Brief pause before reopening ALSA so a wedged capture device can settle.
            await asyncio.sleep(1.5)


async def handle_index(request: web.Request) -> web.Response:
    return web.Response(text=request.app["kiosk_html"], content_type="text/html")


async def handle_meter(request: web.Request) -> web.Response:
    return web.Response(text=request.app["meter_html"], content_type="text/html")


async def handle_now_playing(request: web.Request) -> web.Response:
    service: NowPlayingService = request.app["service"]
    return web.json_response(service.snapshot_state())


async def start_background_tasks(app: web.Application) -> None:
    service: NowPlayingService = app["service"]
    loop = service.simulation_loop() if DEV_MODE else service.recognition_loop()
    app["recognition_task"] = asyncio.create_task(loop)


async def cleanup_background_tasks(app: web.Application) -> None:
    task = app.get("recognition_task")
    if task:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
    await app["service"].close()


def create_app() -> web.Application:
    app = web.Application()
    app["service"] = NowPlayingService()
    app["kiosk_html"] = load_template("kiosk.html")
    app["meter_html"] = load_template(
        "meter.html",
        {"__RMS_THRESHOLD__": f"{RMS_THRESHOLD:.1f}"},
    )
    app.router.add_get("/", handle_index)
    app.router.add_get("/meter", handle_meter)
    app.router.add_get("/api/now-playing", handle_now_playing)
    app.router.add_static("/static/", path=str(STATIC_DIR), name="static")
    app.on_startup.append(start_background_tasks)
    app.on_cleanup.append(cleanup_background_tasks)
    return app


if __name__ == "__main__":
    print(
        f"Starting Vinyl Now Playing on http://127.0.0.1:{PORT} "
        f"(mode={'development simulator' if DEV_MODE else 'ALSA'}, device={ALSA_DEVICE}, "
        f"rms>={RMS_THRESHOLD}, start_hold={START_HOLD_SECONDS}s, idle_hold={IDLE_HOLD_SECONDS}s)"
    )
    web.run_app(create_app(), host=HOST, port=PORT, print=None)
