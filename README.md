# VinylPlayer

A self-hosted, Raspberry Pi-powered now-playing display for vinyl records. It listens to your turntable's audio output, automatically identifies what's playing using ShazamIO, and displays track information, album artwork, and lyrics on a dedicated kiosk display.

Built with Python, ALSA, ShazamIO, and aiohttp, VinylPlayer turns a Raspberry Pi and a small USB audio interface into a dedicated companion for your turntable.

## Interface Preview

<p align="center">
  <img src="assets/kiosk.png" width="70%" alt="VinylPlayer main kiosk" />
  <img src="assets/meter.png" width="29%" alt="VinylPlayer audio diagnostics" />
</p>

<p align="center">
  <sub>Main Now Playing Display · Audio Diagnostics</sub>
</p>

## Features

- **Automatic Track Recognition:** Identifies vinyl records using ShazamIO.
- **Live Now Playing Display:** Shows track title, artist, album, and cover artwork.
- **Audio Signal Detection:** Uses RMS-based audio gating to detect when vinyl playback starts and stops.
- **Lyrics Display:** Retrieves and displays lyrics when available.
- **Audio Diagnostics:** Provides a live RMS meter and gate-state visualization at `/meter`.
- **Raspberry Pi Kiosk:** Runs automatically on boot in a fullscreen Chromium display.
- **Remote Access:** Access the now-playing interface and diagnostics from other devices on your local network.

## Hardware Requirements

- Raspberry Pi 3B+ (or compatible Raspberry Pi)
- microSD card with sufficient storage
- USB audio capture interface with line-level input
- Turntable or audio receiver with line-level output
- HDMI display for the kiosk interface
- Network connection for ShazamIO recognition

## System Overview & Architecture

- **Host & OS Image:** Raspberry Pi 3B+ running Raspberry Pi OS with Desktop (32-bit `armv7l`, Debian 13 Trixie) under `systemd` (`vinyl-now-playing.service`), with project code in `~/vinyl-now-playing` and Python dependencies in `.venv/`. Python `3.13.5` on `armv7l` is the tested runtime environment rather than a strict patch-version lock.
- **Audio Capture & RMS Gating:** Captures line-level audio via ALSA `arecord` (`VINYL_ALSA_DEVICE`, default `plughw:2,0`) and gates recognition using RMS signal levels against `VINYL_RMS_THRESHOLD` (default `150.0`), using start-hold / active / idle-hold states rather than external AVR Telnet polling.
- **Track Recognition & Backend:** Captures audio clips (`VINYL_CLIP_SECONDS`, default `6.0`) when gated active, identifies tracks using `shazamio`, and serves the web UI and `/api/now-playing` via `aiohttp` (`VINYL_HOST` defaults to `0.0.0.0`, `VINYL_PORT` defaults to `8080`).
- **Web UI & `/meter` Diagnostics:** Serves the main kiosk display at `/`, a diagnostic level meter and gate view at `/meter`, and static frontend assets from `/static/` (`static/kiosk.js`, `static/meter.css`, and `static/meter.js`).
- **Kiosk Display & Remote Access:** Runs a Wayland session via `labwc` and launches Chromium in kiosk mode pointing to `http://127.0.0.1:8080`, with GNOME Keyring suppressed (`--password-store=basic` and optional `~/.config/autostart/` `.desktop` overrides) and the pointer moved off-screen with `wlrctl`. Because `VINYL_HOST` defaults to `0.0.0.0`, `/meter` or `/` can also be opened from another device on your LAN via `http://<PI_IP_ADDRESS>:8080`.

### Signal & Application Flow

```mermaid
flowchart LR
    TT[Turntable / Line-Level Input] --> USB[USB Audio Capture Interface]
    USB --> ALSA[ALSA / arecord]
    ALSA --> GATE[RMS Gating & Clip Buffer]
    GATE --> SHAZAMIO[shazamio Recognition]
    SHAZAMIO --> API[aiohttp Backend :8080 /api/now-playing]
    API --> KIOSK[Main Kiosk / - kiosk.js]
    API --> METER[Diagnostics /meter - meter.js]
```

## File & Directory Locations & Deployment Ownership

Repository reference files live in `deploy/` and should stay in sync with installed system files when deployment configuration changes:

- `app.py` — Main Python service (`aiohttp` server for `/`, `/meter`, `/api/now-playing`, and `/static/`, `arecord` line-level capture, RMS audio gating, and `shazamio` recognition).
- `requirements.txt` — Pinned Python dependencies installed into `.venv/`.
- `static/` — Static frontend assets served at `/static/` (`kiosk.js` for the main kiosk display; `meter.css` and `meter.js` for `/meter` polling, gate diagnostics, cover art, and incremental lyrics updates).
- `deploy/vinyl-now-playing.service` — Repository reference copy of `/etc/systemd/system/vinyl-now-playing.service`.
- `deploy/labwc-autostart` — Repository reference copy of `~/.config/labwc/autostart`.
- `.venv/` — Python virtual environment used by `vinyl-now-playing.service`.
- `/etc/systemd/system/vinyl-now-playing.service` — Installed `systemd` unit file managing background execution and boot startup.
- `/etc/systemd/system/vinyl-now-playing.service.d/override.conf` — Installed `systemd` drop-in overrides for `VINYL_*` environment variables.
- `~/.config/labwc/autostart` — Installed Wayland autostart script launching Chromium in kiosk mode and moving the cursor off-screen via `wlrctl`.
- `~/.config/autostart/` — Optional autostart `.desktop` overrides suppressing GNOME Keyring prompts.

## API Reference

- `GET /` — Main Now Playing kiosk interface (`kiosk.js`).
- `GET /meter` — Diagnostic audio level meter, gate state, artwork, and lyrics view (`meter.css`, `meter.js`).
- `GET /static/*` — Static frontend assets (`kiosk.js`, `meter.css`, `meter.js`).
- `GET /api/now-playing` — JSON payload polled by the kiosk and meter frontends:
  - `playing` — Boolean indicating whether a track is currently active/displayed.
  - `title` — Matched track title (or empty/null when idle).
  - `artist` — Matched artist name.
  - `album` — Matched album name.
  - `cover_url` — Cover artwork URL for the matched release.
  - `rms` — Current numeric RMS audio level from line-level capture.
  - `threshold` — Active RMS threshold used for audio gating.
  - `gate_state` — Current audio gating state (for example, `below_threshold`, `start_hold`, or `active`).
  - `lyrics` — Lyric lines for the current match when available.
  - `updated_at` — Unix epoch timestamp (in seconds) of the last state update.

## Step-by-Step Setup (From Scratch)

### 1. Download & Flash Raspberry Pi OS

1. Download Raspberry Pi Imager from [https://www.raspberrypi.com/software/](https://www.raspberrypi.com/software/).
2. Select Device: Raspberry Pi 3.
3. Select OS: Raspberry Pi OS (other) -> Raspberry Pi OS (32-bit) with Desktop (Debian 13 Trixie, `armv7l`).
4. In OS Customization (Edit Settings):
   - Set username to `pi` (matching `/home/pi` and `User=pi` in the service unit) and set a password.
   - Set hostname (for example, `vinylplayer.local` or `VinylPlayer`).
   - Configure Wi-Fi and system timezone.
   - Enable SSH.
5. Flash the image to the microSD card, insert it into the Raspberry Pi 3B+, connect the line-level audio input and HDMI display, and power on.

### 2. Update the System & Install Required OS Packages

1. SSH into the Pi as `pi` using its hostname or local IP.
2. Check your Python version and architecture (`3.13.5` on `armv7l` is the tested baseline):
   ```bash
   python3 --version
   uname -m
   ```
3. Update `apt` packages and install Git, Python venv tools, ALSA utilities, Chromium, and `wlrctl` (used to move the Wayland mouse cursor off-screen):
   ```bash
   sudo apt update && sudo apt full-upgrade -y
   sudo apt install -y git python3-venv python3-pip alsa-utils chromium wlrctl
   ```

### 3. Verify Line-Level Audio Input & Capture Gain

1. List ALSA capture devices and check your USB capture interface card/device numbers (substitute your actual card and device numbers if they differ from `2,0`):
   ```bash
   arecord -l
   ```
2. Open ALSA mixer for the capture card (example uses card `2`), press `F4` for Capture controls, verify capture is unmuted/enabled and set gain to avoid clipping, then press `Esc` to exit:
   ```bash
   alsamixer -c 2
   ```
3. Record a quick test clip from the line-level input (example uses `plughw:2,0`) to confirm signal capture works:
   ```bash
   arecord -D plughw:2,0 -f S16_LE -r 44100 -c 1 -d 5 /tmp/test.wav && rm -f /tmp/test.wav
   ```

### 4. Clone the Repository & Install Python Dependencies

1. Clone the repository and enter the project directory:
   ```bash
   git clone https://github.com/tonybatts/vinyl-player.git ~/vinyl-now-playing
   cd ~/vinyl-now-playing
   ```
2. Create the virtual environment and install pinned dependencies:
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install --upgrade pip
   pip install -r requirements.txt
   ```
3. Test running the server manually and confirm `[http://127.0.0.1:8080](http://127.0.0.1:8080)` (and `/meter`) responds:
   ```bash
   python -u app.py
   ```
   (Press `Ctrl + C` once confirmed.)

### 5. Set Up the systemd Background Service

1. Copy the service file from `deploy/` to `/etc/systemd/system/vinyl-now-playing.service`:
   ```bash
   sudo cp /home/pi/vinyl-now-playing/deploy/vinyl-now-playing.service /etc/systemd/system/vinyl-now-playing.service
   ```
2. Enable and start the service:
   ```bash
   sudo systemctl daemon-reload
   sudo systemctl enable --now vinyl-now-playing.service
   systemctl status vinyl-now-playing.service --no-pager
   ```

### 6. Configure Wayland Kiosk Mode (labwc + Chromium + Cursor Hiding)

1. Ensure desktop auto-login to the Wayland (`labwc`) session is enabled in `sudo raspi-config` (`System Options` -> `Boot / Auto Login` -> `Desktop Autologin`).
2. Copy `deploy/labwc-autostart` to `~/.config/labwc/autostart` so Chromium opens `[http://127.0.0.1:8080](http://127.0.0.1:8080)` in kiosk mode and `wlrctl` moves the pointer off-screen:
   ```bash
   mkdir -p ~/.config/labwc
   cp /home/pi/vinyl-now-playing/deploy/labwc-autostart ~/.config/labwc/autostart
   chmod +x ~/.config/labwc/autostart
   ```
3. Optionally suppress GNOME Keyring unlock popups on boot by overriding keyring autostart entries in `~/.config/autostart/` (skip if you rely on GNOME Keyring for other desktop apps):
   ```bash
   mkdir -p ~/.config/autostart
   for f in /etc/xdg/autostart/gnome-keyring-*.desktop; do
     [ -e "$f" ] && cp "$f" ~/.config/autostart/ && echo "Hidden=true" >> ~/.config/autostart/"$(basename "$f")"
   done
   ```
4. Reboot the Pi to verify end-to-end auto-start:
   ```bash
   sudo reboot
   ```

## Updating an Existing Installation

From `~/vinyl-now-playing`:

1. Pull the latest repository changes:
   ```bash
   git pull
   ```
2. Update Python dependencies if `requirements.txt` changed:
   ```bash
   source .venv/bin/activate
   pip install -r requirements.txt
   ```
3. Sync installed system files if `deploy/vinyl-now-playing.service` or `deploy/labwc-autostart` changed (`systemd` drop-in overrides in `/etc/systemd/system/vinyl-now-playing.service.d/override.conf` are preserved when copying the base unit):
   ```bash
   sudo cp deploy/vinyl-now-playing.service /etc/systemd/system/vinyl-now-playing.service
   cp deploy/labwc-autostart ~/.config/labwc/autostart
   chmod +x ~/.config/labwc/autostart
   ```
4. Reload `systemd`, restart the service, and check status/logs:
   ```bash
   sudo systemctl daemon-reload
   sudo systemctl restart vinyl-now-playing.service
   systemctl status vinyl-now-playing.service --no-pager
   journalctl -u vinyl-now-playing.service -n 50 --no-pager
   ```

## Operational Commands

- **Watch live full-line logs:**
  ```bash
  journalctl -u vinyl-now-playing.service -f -l -o short-precise
  ```
- **View recent logs without following:**
  ```bash
  journalctl -u vinyl-now-playing.service -n 40 -l --no-pager -o short-precise
  ```
- **Restart service or reload unit/override changes:**
  ```bash
  sudo systemctl daemon-reload
  sudo systemctl restart vinyl-now-playing.service
  ```
- **Check service status and endpoints/assets:**
  ```bash
  systemctl status vinyl-now-playing.service --no-pager
  systemctl is-active vinyl-now-playing.service
  for path in / /meter /api/now-playing /static/kiosk.js /static/meter.js /static/meter.css; do
    echo "Checking $path"
    curl -s -o /dev/null -w "HTTP %{http_code} | %{content_type}\n" "http://127.0.0.1:8080$path"
  done
  ```
- **Test line-level capture manually (stop the service first so the capture device is free):**
  ```bash
  sudo systemctl stop vinyl-now-playing.service
  arecord -D plughw:2,0 -f S16_LE -r 44100 -c 1 -d 8 /tmp/clip8.wav
  ls -lh /tmp/clip8.wav
  sudo systemctl start vinyl-now-playing.service
  ```

## Configuration & Tuning

Configure overrides via `sudo systemctl edit vinyl-now-playing.service` (`/etc/systemd/system/vinyl-now-playing.service.d/override.conf`) rather than editing the base unit file directly:

```ini
[Service]
Environment="VINYL_RESCAN_MATCHED_SECONDS=8"
Environment="VINYL_CLIP_SECONDS=4.5"
Environment="VINYL_TRACK_GAP_MIN_SPACING=6"
```

Key environment variables in `app.py`:

- **`VINYL_HOST` / `VINYL_PORT` (defaults `0.0.0.0` / `8080`):** Bind address and port for the `aiohttp` server.
- **`VINYL_ALSA_DEVICE` (default `plughw:2,0`):** ALSA capture device passed to `arecord`.
- **`VINYL_RMS_THRESHOLD` (default `150.0`):** RMS signal level required to gate audio active.
- **`VINYL_CLIP_SECONDS` (default `6.0`; `4.5` in active override):** Clip length analyzed for recognition.
- **`VINYL_RESCAN_MATCHED_SECONDS` (default `7.0`; `8` in active override):** Rescan interval while a track is already matched.
- **`VINYL_RETRY_UNMATCHED_SECONDS` (default `4.0`):** Retry delay when a clip does not match.
- **`VINYL_TRACK_GAP_DIP_SECONDS` / `VINYL_TRACK_GAP_MIN_SPACING` (defaults `1.2` / `6.0`; `6` in active override):** Audio dip and spacing thresholds for detecting track gaps.
- **`VINYL_START_HOLD_SECONDS` / `VINYL_IDLE_HOLD_SECONDS` (defaults `0.5` / `15.0`):** Hold timers for gating start and idle return.

### Network Security

The application defaults to listening on all interfaces (`0.0.0.0`) to
allow remote access to the kiosk and meter from devices on the local LAN.

Port `8080` should only be exposed to trusted networks. Do not forward
this port directly to the public internet.

For additional isolation, restrict access using your router or host
firewall, or configure `VINYL_HOST=127.0.0.1` if remote access is not
required.

## Troubleshooting

- **No track recognition:** Confirm line-level input and capture gain in `alsamixer`, check `arecord -l` and `rms` / `gate_state` on `/meter`, verify `VINYL_RMS_THRESHOLD` matches your signal level, and check internet reachability for `shazamio`.
- **Meter shows API Offline:** Verify `vinyl-now-playing.service` is active (`systemctl status vinyl-now-playing.service`), check `journalctl -u vinyl-now-playing.service -n 50 --no-pager` for Python or port-binding errors, and confirm `http://<PI_IP_ADDRESS>:8080` is reachable from your client device.
- **Artwork doesn't appear or theme stays default:** Check that `cover_url` is populated in `/api/now-playing` and inspect the browser console for image load errors. If artwork loads visually (`<img>`) but dynamic canvas colors do not update, cross-origin artwork hosts without permissive CORS headers can block canvas pixel sampling (`getImageData`), falling back cleanly to the default theme.
- **USB audio card indexing (`plughw:2,0`):** ALSA card numbers can shift after reboots or USB re-enumeration when multiple sound/USB devices are present. Run `arecord -l` to check the current card index and update `VINYL_ALSA_DEVICE` in your `systemd` override if needed.
- **`[arecord] overrun!!!`:** Can appear right after boot or during CPU contention on a Raspberry Pi 3B+; check whether overruns repeat during steady playback and verify CPU/service load.
- **Kiosk autostart & cursor position:** Adjust delays or `wlrctl pointer move 5000 5000` in `~/.config/labwc/autostart` (and `deploy/labwc-autostart`), then reboot with `sudo reboot`.

## Development & Roadmap (`feat/line-audio-gating`)

- **Baseline (`main`):** Initial `app.py` and `.gitignore` snapshot.
- **Feature Branch (`feat/line-audio-gating`):** Transitioning from Denon Telnet state gating to RMS audio signal gating, adding repository files (`README.md`, `requirements.txt`), extracting `/meter` and `kiosk.js` frontend assets served via `/static/`, and tuning recognition timing via `systemd` environment overrides.

## License

VinylPlayer is open source software licensed under the [MIT License](LICENSE).
