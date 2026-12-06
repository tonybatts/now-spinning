# VinylPlayer

Self-hosted Raspberry Pi "now-playing" kiosk for vinyl playback. Captures line-level input audio via ALSA (`arecord`), uses RMS signal gating to detect playback, identifies tracks with `shazamio`, and serves a live web UI (including the main kiosk `/` and level/gate diagnostics at `/meter`) with `aiohttp` on `http://127.0.0.1:8080` for a Chromium kiosk running under `labwc` (Wayland).

## System Overview & Architecture

- **Host & OS Image:** Raspberry Pi 3B+ running Raspberry Pi OS with Desktop (32-bit `armv7l`, Debian 13 Trixie) and Python 3.13.5 under `systemd` (`vinyl-now-playing.service`), with project code in `~/vinyl-player` and Python dependencies in `.venv/`.
- **Audio Capture & RMS Gating:** Captures line-level audio via ALSA `arecord` and gates recognition using RMS signal levels against `SILENCE_RMS_THRESHOLD = 150.0` (idle noise floor is around ~70 RMS; active vinyl playback is typically ~1200–2800+ RMS), using start-hold / active / idle-hold states rather than external AVR Telnet polling.
- **Track Recognition & Backend:** Captures 8-second clips (`CLIP_SECONDS = 8`) when gated active, identifies tracks using `shazamio`, and serves the web UI and `/api/now-playing` via `aiohttp` on `http://127.0.0.1:8080`.
- **Web UI & `/meter` Diagnostics:** Serves the main kiosk display at `/`, a diagnostic level meter and gate view at `/meter`, and static frontend assets from `/static/` (`static/meter.css` and `static/meter.js`).
- **Kiosk Display:** Runs a Wayland session via `labwc` and launches Chromium in kiosk mode pointing to `http://127.0.0.1:8080`, with GNOME Keyring suppressed (`--password-store=basic` and `~/.config/autostart/` `.desktop` overrides) and the pointer moved off-screen with `wlrctl`.

## File & Directory Locations

- `app.py` — Main Python service (`aiohttp` server for `/`, `/meter`, `/api/now-playing`, and `/static/`, `arecord` line-level capture, RMS audio gating, and `shazamio` recognition).
- `static/` — Static frontend assets served at `/static/` (`meter.css` for the `/meter` layout, CSS tokens, and stacked active match card; `meter.js` for polling, gate diagnostics, cover art, and incremental lyrics updates).
- `deploy/` — Deployment reference files (`labwc-autostart` and `vinyl-now-playing.service`).
- `.venv/` — Python 3.13.5 virtual environment used by `vinyl-now-playing.service`.
- `/etc/systemd/system/vinyl-now-playing.service` — `systemd` unit file managing background execution and boot startup.
- `~/.config/labwc/autostart` — Wayland autostart script launching Chromium in kiosk mode and moving the cursor off-screen via `wlrctl`.
- `~/.config/autostart/` — Autostart `.desktop` overrides suppressing GNOME Keyring prompts.

## Step-by-Step Setup (From Scratch)

### 1. Download & Flash Raspberry Pi OS

1. Download Raspberry Pi Imager from https://www.raspberrypi.com/software/.
2. Select Device: Raspberry Pi 3.
3. Select OS: Raspberry Pi OS (other) -> Raspberry Pi OS (32-bit) with Desktop (Debian 13 Trixie, `armv7l`).
4. In OS Customization (Edit Settings):
   - Set hostname (for example, `vinylplayer.local`) and user credentials.
   - Configure Wi-Fi and system timezone.
   - Enable SSH.
5. Flash the image to the microSD card, insert it into the Raspberry Pi 3B+, connect the line-level audio input and HDMI display, and power on.

### 2. Update the System & Install Required OS Packages

1. SSH into the Pi using its hostname or local IP.
2. Update `apt` packages and install Git, Python venv tools, ALSA utilities, Chromium, and `wlrctl` (used to move the Wayland mouse cursor off-screen):
   ```bash
   sudo apt update && sudo apt full-upgrade -y
   sudo apt install -y git python3-venv python3-pip alsa-utils chromium wlrctl
   ```

### 3. Verify Line-Level Audio Input & Capture Gain

1. List ALSA capture devices and identify your line-level input device:
   ```bash
   arecord -l
   ```
2. Open ALSA mixer for the capture card, press `F4` for Capture controls, verify capture is unmuted/enabled and set gain to avoid clipping, then press `Esc` to exit:
   ```bash
   alsamixer -c <CARD_NUM>
   ```
3. Record a quick test clip from the line-level input to confirm signal capture works:
   ```bash
   arecord -D <ALSA_DEVICE> -f S16_LE -r 44100 -c 1 -d 5 /tmp/test.wav && rm -f /tmp/test.wav
   ```

### 4. Clone the Repository & Install Python Dependencies

1. Clone the repository and enter the project directory:
   ```bash
   git clone [https://github.com/tonybatts/vinyl-player.git](https://github.com/tonybatts/vinyl-player.git)
   cd vinyl-player
   ```
2. Create the virtual environment and install pinned dependencies:
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install --upgrade pip
   pip install -r requirements.txt
   ```
3. Test running the server manually and confirm `http://127.0.0.1:8080` (and `/meter`) responds:
   ```bash
   python -u app.py
   ```
   (Press `Ctrl + C` once confirmed.)

### 5. Set Up the systemd Background Service

1. Create `/etc/systemd/system/vinyl-now-playing.service` (adjust `User` and paths if your username or directory differs):

   ```bash
   sudo tee /etc/systemd/system/vinyl-now-playing.service > /dev/null <<'EOF'
   [Unit]
   Description=Vinyl Now-Playing Kiosk Service
   After=network-online.target sound.target
   Wants=network-online.target

   [Service]
   Type=simple
   User=pi
   WorkingDirectory=/home/pi/vinyl-player
   ExecStart=/home/pi/vinyl-player/.venv/bin/python -u /home/pi/vinyl-player/app.py
   Restart=always
   RestartSec=3

   [Install]
   WantedBy=multi-user.target
   EOF
   ```

2. Enable and start the service:
   ```bash
   sudo systemctl daemon-reload
   sudo systemctl enable --now vinyl-now-playing.service
   systemctl status vinyl-now-playing.service --no-pager
   ```

### 6. Configure Wayland Kiosk Mode (labwc + Chromium + Cursor Hiding)

1. Ensure desktop auto-login to the Wayland (`labwc`) session is enabled in `sudo raspi-config` (`System Options` -> `Boot / Auto Login` -> `Desktop Autologin`).
2. Create `~/.config/labwc/autostart` so Chromium opens `http://127.0.0.1:8080` in kiosk mode and `wlrctl` moves the pointer off-screen:
   ```bash
   mkdir -p ~/.config/labwc
   cat <<'EOF' > ~/.config/labwc/autostart
   (sleep 3 && chromium --kiosk --password-store=basic --noerrdialogs --disable-infobars --disable-session-crashed-bubble [http://127.0.0.1:8080](http://127.0.0.1:8080)) &
   (sleep 6 && wlrctl pointer move 5000 5000) &
   EOF
   chmod +x ~/.config/labwc/autostart
   ```
3. Suppress GNOME Keyring unlock popups on boot by overriding keyring autostart entries in `~/.config/autostart/`:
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

## Operational Commands

- **Watch live logs:**
  ```bash
  journalctl -u vinyl-now-playing.service -f
  ```
- **View recent logs without following:**
  ```bash
  journalctl -u vinyl-now-playing.service -n 40 --no-pager
  ```
- **Restart service or reload unit changes:**
  ```bash
  sudo systemctl restart vinyl-now-playing.service
  sudo systemctl daemon-reload
  sudo systemctl restart vinyl-now-playing.service
  ```
- **Check service status and static assets:**
  ```bash
  systemctl status vinyl-now-playing.service --no-pager
  systemctl is-active vinyl-now-playing.service
  curl -s -I [http://127.0.0.1:8080/static/meter.css](http://127.0.0.1:8080/static/meter.css) [http://127.0.0.1:8080/static/meter.js](http://127.0.0.1:8080/static/meter.js) | grep -E "HTTP/|Content-Type:"
  ```
- **Test line-level capture manually (stop the service first so the capture device is free):**
  ```bash
  sudo systemctl stop vinyl-now-playing.service
  arecord -D <ALSA_DEVICE> -f S16_LE -r 44100 -c 1 -d 8 /tmp/clip8.wav
  ls -lh /tmp/clip8.wav
  sudo systemctl start vinyl-now-playing.service
  ```

## Configuration & Tuning

- **Silence threshold (`SILENCE_RMS_THRESHOLD`, default `150.0`):** Raise if dead air or line noise triggers `[unmatched]` lookups or false gate opens; lower if quiet passages are skipped.
- **Clip duration (`CLIP_SECONDS`, default `8`):** Increase (e.g., `10` or `12`) if complex tracks miss recognition; decrease for faster turnarounds between tracks.
- **Line-level input & capture gain:** Keep the capture channel unmuted and set gain via `alsamixer -c <CARD_NUM>` (`F4` for Capture controls, Up/Down arrows, `Esc` to exit) so vinyl playback reaches healthy levels without clipping.
- **Kiosk autostart & cursor position:** Adjust delays or `wlrctl pointer move 5000 5000` in `~/.config/labwc/autostart`, then reboot with `sudo reboot`.

## Development & Roadmap (`feat/line-audio-gating`)

- **Baseline (`main`):** Initial `app.py` and `.gitignore` snapshot.
- **Feature Branch (`feat/line-audio-gating`):** Transitioning from Denon Telnet state gating to RMS audio signal gating, adding repository files (`README.md`, `requirements.txt`), and extracting `/meter` frontend assets into `static/meter.css` and `static/meter.js` served via `/static/`.
