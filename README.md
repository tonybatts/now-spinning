# NowSpinning

A self-hosted, Raspberry Pi-powered now-playing display for vinyl records. It listens to your turntable's audio output, identifies tracks using ShazamIO, and displays track information, album artwork, and lyrics on a dedicated kiosk display.

Built with Python, ALSA, ShazamIO, and aiohttp.

## Interface Preview

<p align="center">
  <img src="assets/kiosk.png" width="75%" alt="NowSpinning main kiosk" />
  <img src="assets/meter.jpg" width="23%" alt="NowSpinning audio diagnostics" />
</p>

<p align="center">
  <sub>Main Now Playing Display · Audio Diagnostics</sub>
</p>

## Features

- **Automatic Track Recognition:** Identifies vinyl records using ShazamIO.
- **Now Playing Display:** Shows track title, artist, album, and cover artwork.
- **Audio Detection:** Uses RMS-based audio gating to detect playback.
- **Lyrics:** Displays lyrics when available.
- **Audio Diagnostics:** Live RMS meter and gate-state visualization at `/meter`.
- **Raspberry Pi Kiosk:** Automatically launches a fullscreen Chromium display on boot.
- **Remote Access:** View the interface from other devices on your local network.

## Hardware Requirements

- Raspberry Pi 3B+ (or compatible)
- microSD card
- USB audio capture interface with line-level input
- Turntable or audio receiver with line-level output
- HDMI display
- Network connection for ShazamIO recognition

## Architecture

```mermaid
flowchart LR
    TT[Turntable / Line-Level Input] --> USB[USB Audio Interface]
    USB --> ALSA[ALSA / arecord]
    ALSA --> GATE[RMS Audio Gating]
    GATE --> SHAZAMIO[ShazamIO Recognition]
    SHAZAMIO --> API[aiohttp Backend]
    API --> KIOSK[Now Playing Display]
    API --> METER[Audio Diagnostics]
```

The application captures audio through ALSA, monitors signal levels using RMS gating, and periodically sends audio clips to ShazamIO for recognition.

An aiohttp server provides the web interface and JSON API. The Raspberry Pi runs Chromium in kiosk mode, while other devices can access the interface over the local network.

## Installation & Setup

The following instructions describe my tested setup:

- Raspberry Pi 3B+
- Raspberry Pi OS with Desktop (32-bit, Debian 13 Trixie)
- Python 3.13.5 (`armv7l`)
- Username: `pi`

These instructions assume a fresh Raspberry Pi installation. No prior Python or Linux experience is required.

### 1. Install Raspberry Pi OS

Start by downloading and installing [Raspberry Pi Imager](https://www.raspberrypi.com/software/) on your computer.

Insert your microSD card and open Raspberry Pi Imager.

Select the following:

- **Device:** Raspberry Pi 3
- **Operating System:** Raspberry Pi OS (other) → Raspberry Pi OS (32-bit) with Desktop

Before writing the image, open OS Customization (Edit Settings) and configure:

- **Username:** `pi`
- **Password:** Choose a password for your Pi.
- **Hostname:** `NowSpinning`
- **Wireless LAN:** Configure your Wi-Fi network if using wireless.
- **Locale Settings:** Set your timezone and keyboard layout.
- **Remote Access:** Enable SSH.

The username is important because the included systemd service is configured to run under the `pi` account.

Save your settings and flash the image to the microSD card.

Once flashing is complete:

1. Insert the microSD card into your Raspberry Pi.
2. Connect your USB audio interface.
3. Connect your HDMI display.
4. Connect your network cable if using Ethernet.
5. Power on the Raspberry Pi.

You can complete the remaining steps directly on the Pi or connect remotely using SSH.

### 2. Connect to the Raspberry Pi

If you're connecting from another computer, open a terminal and connect using SSH:

```bash
ssh pi@NowSpinning.local
```

If the hostname doesn't resolve, use the Raspberry Pi's local IP address instead:

```bash
ssh pi@<PI_IP_ADDRESS>
```

Replace `<PI_IP_ADDRESS>` with your Raspberry Pi's actual IP address.

Accept the connection prompt if this is your first connection, then enter the password you configured in Raspberry Pi Imager.

Once connected, you're ready to install the required software.

### 3. Update the System & Install Dependencies

First, update the Raspberry Pi's operating system:

```bash
sudo apt update && sudo apt full-upgrade -y
```

Install the packages required by NowSpinning:

```bash
sudo apt install -y git python3-venv python3-pip alsa-utils chromium wlrctl
```

These packages provide:

- **Git:** Downloads the NowSpinning project from GitHub.
- **Python venv / pip:** Creates the Python environment and installs application dependencies.
- **ALSA utilities:** Provides audio capture and mixer tools.
- **Chromium:** Displays the NowSpinning interface in kiosk mode.
- **wlrctl:** Allows the kiosk script to move the mouse cursor off-screen.

Verify your Python version and system architecture:

```bash
python3 --version
uname -m
```

The tested environment uses Python 3.13.5 on `armv7l`.

### 4. Configure & Test Audio Input

NowSpinning needs access to the audio output from your turntable or receiver.

Connect your USB audio capture interface and identify its ALSA device.

List available recording devices:

```bash
arecord -l
```

Look for your USB audio interface in the output. You'll see a card number and device number.

For example:

```text
card 2: Device [USB Audio Device], device 0: USB Audio
```

In this example, the device is `plughw:2,0`.

Your card number may be different depending on the connected hardware.

#### Configure Capture Gain

Open the ALSA mixer for your USB audio interface:

```bash
alsamixer -c 2
```

Replace `2` with your actual card number.

Press `F4` to switch to capture controls.

Verify that:

- Audio capture is enabled.
- The capture input isn't muted.
- Capture gain is set to an appropriate level.

Use the arrow keys to adjust levels. Avoid setting the gain so high that the audio clips or distorts.

Press `Esc` to exit.

#### Test Audio Capture

Run the following command to record a short test clip:

```bash
arecord -D plughw:2,0 -f S16_LE -r 44100 -c 1 -d 5 /tmp/test.wav
```

Replace `plughw:2,0` with your actual audio device.

This records five seconds of audio from your line-level input.

If the command completes successfully, your Raspberry Pi is receiving audio.

You can optionally listen to the recording or inspect it to verify that the signal is clean.

### 5. Download NowSpinning & Install Python Dependencies

Clone the repository into your home directory:

```bash
git clone https://github.com/tonybatts/now-spinning.git ~/vinyl-now-playing
```

Navigate into the project directory:

```bash
cd ~/vinyl-now-playing
```

Create a Python virtual environment:

```bash
python3 -m venv .venv
```

Activate the environment:

```bash
source .venv/bin/activate
```

Upgrade pip and install the project dependencies:

```bash
pip install --upgrade pip
pip install -r requirements.txt
```

The virtual environment keeps NowSpinning's Python dependencies isolated from the rest of the Raspberry Pi.

#### Test the Application

Before configuring automatic startup, verify that the application runs correctly.

Start the server:

```bash
python -u app.py
```

Open a browser on the Raspberry Pi and visit:

- Main interface: `http://127.0.0.1:8080`
- Audio diagnostics: `http://127.0.0.1:8080/meter`

You should see the NowSpinning interface and the audio diagnostics page.

If everything loads correctly, return to the terminal and press `Ctrl+C` to stop the application.

### 6. Configure the Background Service

NowSpinning uses systemd to run the application automatically in the background whenever the Raspberry Pi starts.

Copy the included service file into the systemd configuration directory:

```bash
sudo cp ~/vinyl-now-playing/deploy/vinyl-now-playing.service /etc/systemd/system/vinyl-now-playing.service
```

Tell systemd to reload its configuration:

```bash
sudo systemctl daemon-reload
```

Enable the service and start it immediately:

```bash
sudo systemctl enable --now vinyl-now-playing.service
```

Verify that the service is running:

```bash
systemctl status vinyl-now-playing.service --no-pager
```

You should see `Active: active (running)` in the output.

If the service fails to start, check its logs:

```bash
journalctl -u vinyl-now-playing.service -n 50 --no-pager
```

### 7. Configure the Raspberry Pi Kiosk Display

The final step is configuring the Raspberry Pi to automatically open NowSpinning in fullscreen mode when it boots.

This uses the Raspberry Pi desktop's Wayland session, labwc, and Chromium.

#### Enable Desktop Autologin

Open the Raspberry Pi configuration utility:

```bash
sudo raspi-config
```

Navigate to:

`System Options → Boot / Auto Login → Desktop Autologin`

Select Desktop Autologin so the Raspberry Pi automatically enters its desktop session without requiring a login.

Exit the configuration utility.

#### Configure Kiosk Autostart

The repository includes a `labwc-autostart` script that launches Chromium in kiosk mode and moves the mouse cursor off-screen.

Create the labwc configuration directory:

```bash
mkdir -p ~/.config/labwc
```

Copy the included autostart script:

```bash
cp ~/vinyl-now-playing/deploy/labwc-autostart ~/.config/labwc/autostart
```

Make the script executable:

```bash
chmod +x ~/.config/labwc/autostart
```

The script automatically opens:

`http://127.0.0.1:8080`

in fullscreen Chromium when the desktop session starts.

#### Optional: Suppress GNOME Keyring Prompts

Depending on your Raspberry Pi OS configuration, GNOME Keyring may display unlock prompts during startup.

If these appear on your kiosk display, you can suppress its autostart entries:

```bash
mkdir -p ~/.config/autostart

for f in /etc/xdg/autostart/gnome-keyring-*.desktop; do
  [ -e "$f" ] && cp "$f" ~/.config/autostart/ && \
    echo "Hidden=true" >> ~/.config/autostart/"$(basename "$f")"
done
```

This step is optional. Skip it if you rely on GNOME Keyring for other desktop applications.

#### Reboot & Verify

Everything should now be configured.

Reboot the Raspberry Pi:

```bash
sudo reboot
```

After restarting, the Raspberry Pi should:

1. Automatically log into the desktop.
2. Start the NowSpinning background service.
3. Launch Chromium in fullscreen kiosk mode.
4. Display the NowSpinning interface.

If everything is working, you're all set!

You can also access the interface from another device on your local network using the Raspberry Pi's IP address:

- `http://<PI_IP_ADDRESS>:8080`
- `http://<PI_IP_ADDRESS>:8080/meter`

## Updating

To update an existing installation, connect to the Raspberry Pi and navigate to the project directory:

```bash
cd ~/vinyl-now-playing
```

Pull the latest changes:

```bash
git pull
```

If Python dependencies have changed, update them:

```bash
source .venv/bin/activate
pip install -r requirements.txt
```

If deployment files have changed, copy the updated versions:

```bash
sudo cp deploy/vinyl-now-playing.service /etc/systemd/system/
cp deploy/labwc-autostart ~/.config/labwc/autostart
chmod +x ~/.config/labwc/autostart
```

Reload systemd and restart the application:

```bash
sudo systemctl daemon-reload
sudo systemctl restart vinyl-now-playing.service
```

Check the service status:

```bash
systemctl status vinyl-now-playing.service --no-pager
```

## Configuration

Application settings can be configured through a systemd override rather than modifying the base service file.

Open the override editor:

```bash
sudo systemctl edit vinyl-now-playing.service
```

Example configuration:

```ini
[Service]
Environment="VINYL_RESCAN_MATCHED_SECONDS=8"
Environment="VINYL_CLIP_SECONDS=4.5"
Environment="VINYL_TRACK_GAP_MIN_SPACING=6"
```

Save and exit the editor, then reload systemd and restart the service:

```bash
sudo systemctl daemon-reload
sudo systemctl restart vinyl-now-playing.service
```

### Environment Variables

| Variable                        |      Default | Description                                  |
| ------------------------------- | -----------: | -------------------------------------------- |
| `VINYL_HOST`                    |    `0.0.0.0` | Server bind address                          |
| `VINYL_PORT`                    |       `8080` | Server port                                  |
| `VINYL_ALSA_DEVICE`             | `plughw:2,0` | ALSA capture device                          |
| `VINYL_RMS_THRESHOLD`           |      `150.0` | Audio detection threshold                    |
| `VINYL_CLIP_SECONDS`            |        `6.0` | Audio clip length for recognition            |
| `VINYL_RESCAN_MATCHED_SECONDS`  |        `7.0` | Rescan interval for matched tracks           |
| `VINYL_RETRY_UNMATCHED_SECONDS` |        `4.0` | Retry interval when no match is found        |
| `VINYL_TRACK_GAP_DIP_SECONDS`   |        `1.2` | Audio dip duration for track gap detection   |
| `VINYL_TRACK_GAP_MIN_SPACING`   |        `6.0` | Minimum spacing between track gap detections |
| `VINYL_START_HOLD_SECONDS`      |        `0.5` | Delay before activating audio detection      |
| `VINYL_IDLE_HOLD_SECONDS`       |       `15.0` | Delay before returning to idle               |

### Network Access

By default, the application listens on all network interfaces (`0.0.0.0`) to allow access from other devices on your local network.

Access the interface using your Raspberry Pi's IP address:

- `http://<PI_IP_ADDRESS>:8080`
- `http://<PI_IP_ADDRESS>:8080/meter`

Only expose port `8080` to trusted networks. Do not forward it directly to the public internet.

## Troubleshooting

**No track recognition**

- Verify the audio input using `arecord -l` and `alsamixer`.
- Check the RMS level and gate state at `/meter`.
- Adjust `VINYL_RMS_THRESHOLD` if necessary.
- Confirm the Raspberry Pi has internet access for ShazamIO recognition.

**API Offline**

- Check the service status with `systemctl status vinyl-now-playing.service`.
- Inspect logs with `journalctl -u vinyl-now-playing.service -n 50 --no-pager`.
- Verify port `8080` is available.

**No album artwork**

- Check whether `cover_url` is populated in `/api/now-playing`.
- Inspect the browser console for image loading errors.
- Some artwork hosts restrict cross-origin canvas access, which can prevent dynamic theme color extraction.

**Audio device not found**

- Run `arecord -l` to check the current ALSA card number.
- ALSA device numbering can change after reboots or when USB devices are reconnected.
- Update `VINYL_ALSA_DEVICE` in your systemd override if necessary.

**Kiosk doesn't launch**

- Verify desktop autologin is enabled.
- Check `~/.config/labwc/autostart`.
- Verify the Chromium startup command.
- Check that `wlrctl` is installed.

**Audio capture overruns**

- Occasional `[arecord] overrun!!!` messages may occur during startup or periods of high CPU usage.
- Check whether overruns continue during normal playback.
- Verify that the Raspberry Pi isn't under excessive CPU load.

## License

NowSpinning is open source software licensed under the [MIT License](LICENSE).
