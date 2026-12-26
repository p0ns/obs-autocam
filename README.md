# OBS AutoCam

Let OBS follow a person between cameras. AutoCam scores stills from OBS sources locally and switches the **Program** scene when another view stays better. An OBS dock lets you include or exclude cameras while it runs.

## Quick start

1. In OBS Studio 28 or newer, create a scene per view and add each camera as a source. Verify that each source keeps delivering live frames when its scene is hidden. For example, use **Keepalive** on NDI inputs or disable **Close file when inactive** and **Restart playback when source becomes active** on network media inputs.
2. Turn on **Tools → WebSocket Server Settings → Enable WebSocket server**. Keep authentication enabled. Note the password and port.
3. Install [uv](https://docs.astral.sh/uv/). From this directory, copy the example and edit the copy to match your OBS names:

   ```sh
   cp config.example.toml config.toml
   ```

   Each `[[camera]]` needs a unique `scene` (layout to switch to) and a `source` (feed to analyze). The optional `label` is for the dock. They need not be the same name. For instance, the scene may include overlays while the source is just the camera.
4. With OBS open, test **off air** first:

   ```sh
   python3 autocam.py --check
   uv run --script autocam.py
   ```

   The check only validates local settings. The second command installs dependencies, prompts for the OBS password, and starts automatic switching. For unattended use, supply `OBS_WEBSOCKET_PASSWORD` through your process environment. The default YOLO model downloads on first use; you can specify a trusted local weights file instead.
5. In **Docks → Custom Browser Docks…** add a dock named **AutoCam** with URL **http://127.0.0.1:17863/**. Click **Apply**, then drag the dock where you want it. This is a dock, not a Browser Source in the live scene. If OBS opened first, refresh the dock after starting AutoCam.

## While running

- **Off** skips detection and automatic cuts to that scene. It doesn't hide or turn off the camera. Manual switching is still possible. Disabling the on-air camera does not immediately cut away.
- Turn every switch off to pause. **PGM** marks the current Program scene. Choices persist in a sibling `*.roster.json` file, separate from your camera configuration.
- AutoCam reconnects if OBS restarts. Stop it with Ctrl+C. Restart after editing the camera list. Use `uv run --script autocam.py --verbose` to print per-round scores.

## How it chooses

AutoCam checks the strongest person detection in each enabled feed. It prefers larger, centered detections and penalizes horizontal clipping. It detects **any person**, not a particular identity. A challenger must exceed the current score by `margin` for `confirm` seconds. `min_hold` limits the frequency of automatic cuts. An empty `idle_scene` keeps the last view when no one is visible.

The example targets four rounds per second. Actual speed depends on the number of feeds and your hardware. Inference uses Apple Metal when available and CPU otherwise. If switching lags, first verify that the camera itself isn't buffered; then adjust the detection interval and screenshot width.

## Privacy and development

Stills are processed in memory. The dock binds only to loopback and receives scene names, labels, and toggle/Program state, not frames or the OBS password. It trusts local processes on this computer. Do not expose or proxy the dock. The WebSocket connection is intended for a local OBS instance.

Keep your own configuration, model files, roster, and logs out of commits. This repository includes no camera sender, vendor bridge, or model weights. Check the terms of any third-party dependencies and weights you use.

Run the offline tests with Python 3.11+ (no camera, OBS, or model required):

```sh
python3 -m unittest -v
```
