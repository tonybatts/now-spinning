# VinylPlayer

Self-hosted Raspberry Pi "now-playing" kiosk for vinyl playback. Captures input audio via ALSA (arecord), identifies tracks with shazamio, polls a Denon AVR-S970H over Telnet to gate recognition, and serves a live web UI with aiohttp on http://127.0.0.1:8080 for a Chromium kiosk running under labwc (Wayland).

## System Overview & Architecture

- Host & OS Image: Raspberry Pi 3B+ running Raspberry Pi OS with Desktop (32-bit armv7l, Debian 13 Trixie) and Python 3.13.5 under systemd (vinyl-now-playing.service), with project code in the project directory and Python dependencies in .venv/.
- Audio Capture & Recognition: Captures 8-second clips (CLIP_SECONDS = 8) via ALSA arecord from plughw:2,0 (Antlion ModMic USB), filters out silence/noise below SILENCE_RMS_THRESHOLD = 150.0 (idle noise floor is around ~70 RMS; active vinyl playback is typically ~1200-2800+ RMS), identifies tracks using shazamio, and serves the web UI via aiohttp on http://127.0.0.1:8080.
- AVR Sync & Gating: Polls the Denon AVR-S970H (configured via DENON_HOST / IP on TCP port 23) every 10 seconds when idle/gated. Recognition runs only when the AVR is powered on (PWON) and set to CD (SICD); switching inputs or powering off resets kiosk state to idle without recording or calling Shazam. Uses the AVR's "Video Select" feature to view the Pi's HDMI kiosk display alongside turntable audio.
- Kiosk Display: Runs a Wayland session via labwc and launches Chromium in kiosk mode pointing to http://127.0.0.1:8080, with GNOME Keyring suppressed (--password-store=basic and ~/.config/autostart/ .desktop overrides) and the pointer moved off-screen with wlrctl.

## File & Directory Locations

- app.py — Main Python service (aiohttp server, Denon Telnet PWON/SICD polling, arecord capture on plughw:2,0, RMS gate, and shazamio recognition).
- .venv/ — Python 3.13.5 virtual environment used by vinyl-now-playing.service.
- /etc/systemd/system/vinyl-now-playing.service — systemd unit file managing background execution and boot startup.
- ~/.config/labwc/autostart — Wayland autostart script launching Chromium in kiosk mode and moving the cursor off-screen via wlrctl.
- ~/.config/autostart/ — Autostart .desktop overrides suppressing GNOME Keyring prompts.

## Step-by-Step Setup (From Scratch)

### 1. Download & Flash Raspberry Pi OS

1. Download Raspberry Pi Imager from https://www.raspberrypi.com/software/.
2. Select Device: Raspberry Pi 3.
3. Select OS: Raspberry Pi OS (other) -> Raspberry Pi OS (32-bit) with Desktop (Debian 13 Trixie, armv7l).
4. In OS Customization (Edit Settings):
   - Set hostname (for example, vinylplayer.local) and user credentials.
   - Configure Wi-Fi and system timezone.
   - Enable SSH.
5. Flash the image to the microSD card, insert it into the Raspberry Pi 3B+, connect the USB microphone and HDMI to the Denon AVR-S970H, and power on.

### 2. Update the System & Install Required OS Packages

1. SSH into the Pi using its hostname or local IP.
2. Update apt packages and install Git, Python venv tools, ALSA utilities, Chromium, and wlrctl (used to move the Wayland mouse cursor off-screen):
   sudo apt update && sudo apt full-upgrade -y
   sudo apt install -y git python3-venv python3-pip alsa-utils chromium wlrctl

### 3. Verify the USB Microphone & Capture Gain

1. Confirm the USB microphone appears as capture card 2 (plughw:2,0):
   arecord -l
2. Open ALSA mixer for card 2, press F4 for Capture controls, set the capture gain level, and press Esc to exit:
   alsamixer -c 2
3. Record a quick test clip to verify audio input works:
   arecord -D plughw:2,0 -f S16_LE -r 44100 -c 1 -d 5 /tmp/test.wav && rm -f /tmp/test.wav

### 4. Clone the Repository & Install Python Dependencies

1. Clone the repository and enter the project directory:
   git clone https://github.com/tonybatts/vinyl-player.git
   cd vinyl-player
2. Create the virtual environment and install pinned dependencies:
   python3 -m venv .venv
   source .venv/bin/activate
   pip install --upgrade pip
   pip install -r requirements.txt
3. Test running the server manually and confirm http://127.0.0.1:8080 responds:
   python -u app.py
   (Press Ctrl + C once confirmed.)

### 5. Configure Denon AVR-S970H Network & Video Select

1. Reserve a static DHCP IP for the Denon AVR-S970H in your router and ensure Network Control / IP Control is enabled so Telnet port 23 is reachable.
2. Verify reachability from the Pi:
   ping -c 3 <DENON_AVR_IP>
3. On the Denon AVR-S970H, select the CD input for turntable audio and use the AVR's Video Select option to route the Pi's HDMI input to the TV while listening to CD.

### 6. Set Up the systemd Background Service

1. Create /etc/systemd/system/vinyl-now-playing.service (adjust User and paths if your username or directory differs):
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

2. Enable and start the service:
   sudo systemctl daemon-reload
   sudo systemctl enable --now vinyl-now-playing.service
   systemctl status vinyl-now-playing.service --no-pager

### 7. Configure Wayland Kiosk Mode (labwc + Chromium + Cursor Hiding)

1. Ensure desktop auto-login to the Wayland (labwc) session is enabled in sudo raspi-config (System Options -> Boot / Auto Login -> Desktop Autologin).
2. Create ~/.config/labwc/autostart so Chromium opens http://127.0.0.1:8080 in kiosk mode and wlrctl moves the pointer off-screen:
   mkdir -p ~/.config/labwc
   cat <<'EOF' > ~/.config/labwc/autostart
   (sleep 3 && chromium --kiosk --password-store=basic --noerrdialogs --disable-infobars --disable-session-crashed-bubble http://127.0.0.1:8080) &
   (sleep 6 && wlrctl pointer move 5000 5000) &
   EOF
   chmod +x ~/.config/labwc/autostart
3. Suppress GNOME Keyring unlock popups on boot by overriding keyring autostart entries in ~/.config/autostart/:
   mkdir -p ~/.config/autostart
   for f in /etc/xdg/autostart/gnome-keyring-\*.desktop; do
   [ -e "$f" ] && cp "$f" ~/.config/autostart/ && echo "Hidden=true" >> ~/.config/autostart/"$(basename "$f")"
   done
4. Reboot the Pi to verify end-to-end auto-start:
   sudo reboot

## Operational Commands

- Watch live logs:
  journalctl -u vinyl-now-playing.service -f
- View recent logs without following:
  journalctl -u vinyl-now-playing.service -n 40 --no-pager
- Restart service or reload unit changes:
  sudo systemctl restart vinyl-now-playing.service
  sudo systemctl daemon-reload
  sudo systemctl restart vinyl-now-playing.service
- Check service status and AVR reachability:
  systemctl status vinyl-now-playing.service --no-pager
  systemctl is-active vinyl-now-playing.service
  ping -c 5 <DENON_AVR_IP>
- Test mic capture manually (stop the service first so plughw:2,0 is free):
  sudo systemctl stop vinyl-now-playing.service
  arecord -D plughw:2,0 -f S16_LE -r 44100 -c 1 -d 8 /tmp/clip8.wav
  ls -lh /tmp/clip8.wav
  sudo systemctl start vinyl-now-playing.service

## Configuration & Tuning

- Silence threshold (SILENCE_RMS_THRESHOLD, default 150.0): Raise if dead air or room noise triggers [unmatched] lookups; lower if quiet passages are skipped.
- Clip duration (CLIP_SECONDS, default 8): Increase (e.g., 10 or 12) if complex tracks miss recognition; decrease for faster turnarounds between tracks.
- Denon AVR polling (port 23, 10s interval, PWON + SICD): Update the AVR IP/host in app.py if needed and keep it reserved in DHCP.
- Microphone & capture gain: Keep the mic unmuted (Omni in quiet rooms for fuller response, Uni if room noise intrudes). Adjust gain via alsamixer -c 2 (F4 for Capture controls, Up/Down arrows, Esc to exit).
- Kiosk autostart & cursor position: Adjust delays or wlrctl pointer move 5000 5000 in ~/.config/labwc/autostart, then reboot with sudo reboot.

## Development & Roadmap (feat/line-audio-gating)

- Baseline (main): Initial app.py and .gitignore snapshot.
- Current Feature Branch (feat/line-audio-gating): Adding baseline repository files (README.md, requirements.txt) first, then transitioning from Denon Telnet state gating to signal-based line-level audio gating.
