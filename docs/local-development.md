# Local Development

NowSpinning includes a development simulator that lets you test the kiosk interface locally without a turntable or audio input device. The simulator bypasses the normal Shazam recognition pipeline and uses sample track data instead.

## macOS Setup

Create a dedicated virtual environment for Mac development in the project folder:

```bash
python3 -m venv .venv-mac
source .venv-mac/bin/activate
```

Install the project dependencies from the root `requirements.txt` file:

```bash
python -m pip install -r requirements.txt
```

## Start Development Mode

From the project root, activate the virtual environment and run:

```bash
source .venv-mac/bin/activate
VINYL_DEV_MODE=1 python app.py
```

Open the kiosk interface:

- Kiosk: http://localhost:8080
- Audio meter: http://localhost:8080/meter

The simulator cycles through sample tracks and periodically returns to the idle screen. This allows you to test artwork loading, album themes, track metadata, lyrics, and meter diagnostics without connecting a turntable.

## Stop the Server

Press `Ctrl+C` in the terminal.

## Production Mode

Development mode is enabled only when `VINYL_DEV_MODE=1` is explicitly set.

On the Raspberry Pi, run the application normally without that environment variable. The application will use its regular ALSA audio capture and Shazam recognition pipeline.
