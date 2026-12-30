# Prusa OSD

Add live print status to an RTSP camera feed. Prusa OSD reads [PrusaLink](https://github.com/prusa3d/Prusa-Link-Web), draws the readings along the bottom of the picture, and serves the result over **WebRTC** and **RTSP**.

![Prusa OSD live camera view showing a print at 15% with 2h 36m left, a 250°C nozzle and a 90°C bed](docs/prusa-osd.jpg)

One Docker container runs the whole service. FFmpeg encodes the overlay into a single H.264 stream, and [MediaMTX](https://mediamtx.org/) shares it across viewers. The original camera feed stays available. The service is video-only and does not record footage or control the printer.

## Quick start

You need Docker Engine on Linux or Docker Desktop on macOS, a printer with PrusaLink enabled, and a camera with local RTSP streaming over TCP. The Dockerfile targets `amd64` and `arm64`, including [Raspberry Pi 4 and 5](#raspberry-pi-4-and-5). Docker Compose is optional.

### 1. Start the server

Clone the repository and build the image:

```sh
git clone https://github.com/dr-dronedoctor/prusa-osd.git
cd prusa-osd
docker build -t prusa-osd:local .
```

Keep `IP=127.0.0.1` to watch on this computer. To watch from another device, set `IP` to the **Docker host's LAN address**, for example `192.168.1.20`. For unattended setup, see [Environment settings](#environment-settings).

```sh
IP=127.0.0.1
docker run -d --name prusa-osd --restart unless-stopped \
  -v prusa-osd-settings:/data \
  -e SERVER_IP="$IP" \
  -p "$IP:8889:8889/tcp" \
  -p "$IP:8189:8189/udp" \
  -p "$IP:8554:8554/tcp" \
  prusa-osd:local
```

**Anyone who can reach the viewing ports can watch the stream.** The admin password or code protects settings only. Keep the ports on a trusted network. The player uses plain HTTP, so use localhost, an SSH tunnel or an HTTPS reverse proxy when entering credentials over an untrusted network.

### 2. Connect the printer and camera

Open [Settings](http://127.0.0.1:8889/printer#settings). If you changed `IP`, replace `127.0.0.1` in the link with that address.

For a fixed admin password, set `ADMIN_PASSWORD` in a private `.env` file and add `--env-file .env` before the image name in `docker run`. Compose reads `.env` automatically. Recreate the container to change the password. The server never prints it or saves it in the settings volume.

To **disable the settings password**, leave `ADMIN_PASSWORD` empty and add `-e DISABLE_ADMIN_PASSWORD=1` to `docker run` before the image name, or set `DISABLE_ADMIN_PASSWORD=1` in `.env`. Recreate the container. **Anyone who can reach the player can then edit settings.** Keep the player bound to localhost unless you trust everyone on the network. Docker-managed fields remain read-only and the printer still requires PrusaLink credentials.

By default, if `ADMIN_PASSWORD` is unset or empty, the server generates a new code on each start. Get it from the startup log:

```sh
docker logs prusa-osd 2>&1 | grep 'Settings admin code:' | tail -n 1
```

1. If prompted, enter the password or generated code and select **Unlock settings**.
2. In **Printer IP**, enter the IPv4 address shown by PrusaLink, such as `192.168.1.52`. Choose **API key** or **Username and password** and enter the printer's local credentials. The default username is `maker`.
3. Select **Test connection**. This checks PrusaLink without saving anything. A successful check shows the printer's current state.
4. In **Camera IP**, enter the camera's IPv4 address, such as `192.168.1.53`. For a [Buddy3D camera](https://help.prusa3d.com/article/buddy3d-camera_821264), **set the camera's streaming mode to RTSP in Prusa Connect**. Prusa OSD requires an RTSP camera feed. Its browser player still uses WebRTC.
5. Choose a **Video profile** and select **Save and apply**. The first frame can take a few seconds to arrive.

Both IP fields take **just the address**. The server uses `http://<printer-ip>/api/v1/status` and `rtsp://<camera-ip>/live` (port 554). Use [environment settings](#environment-settings) for cameras that need a login, another path or a custom port.

### 3. Watch the stream

| Viewer | Address on the Docker host | Ports |
| --- | --- | --- |
| Browser (WebRTC) | [Open the player](http://127.0.0.1:8889/printer) | TCP 8889 for the page, UDP 8189 for video |
| VLC, Home Assistant or an NVR | `rtsp://127.0.0.1:8554/printer` | TCP 8554; select RTSP over TCP |

For example, if the Docker host is `192.168.1.20`, open `http://192.168.1.20:8889/printer` or `rtsp://192.168.1.20:8554/printer`.

The overlay updates every two seconds. It hides job details when the printer is idle and omits unavailable readings. After six seconds without a valid PrusaLink response, video continues with **Printer status unavailable** until the printer responds again.

## CORE One with INDX

If PrusaLink reports multiple enabled heads and one active head in `printer.tools`, the overlay shows the selected tool automatically. For example, **T2 215°C** means the second tool is active. A single head or an MMU feeder slot keeps the **Nozzle** label.

If your INDX firmware only reports nozzle temperature, use the printer's `active_extruder` metric:

1. Add the following options before `prusa-osd:local` in the [Docker run command](#1-start-the-server). Replace `192.168.1.20` with the Docker host's LAN IP. If the container already exists, [recreate it](#manage-the-container) with these options.

   ```sh
   -e INDX_METRICS=1 -p 192.168.1.20:8514:8514/udp
   ```

2. On the printer, open **Settings → Network → Metrics & Log**. Set **Host** to the same LAN IP, set **Metrics Port** to `8514`, and turn on **Enable Metrics**.
3. Allow UDP 8514 from the printer through the host firewall. You can keep the viewing ports on localhost. If several printers send metrics, add `-e INDX_MAC=aa:bb:cc:dd:ee:ff` using the Buddy board MAC from the metrics header.

Buddy v4 metrics are unauthenticated. For INDX, indices `0–7` map to `T1–T8`. Index `8` means parked. Parking or six seconds without a tool reading clears the label. PrusaLink continues to supply job status and temperatures.

## Raspberry Pi 4 and 5

Use **64-bit Raspberry Pi OS** and [Docker Engine for Debian arm64](https://docs.docker.com/engine/install/debian/). Build on the Pi using the same quick start. Choose **Raspberry Pi** in Settings and clear any previous size or frame-rate overrides.

| Profile | Maximum picture size | Frame rate | H.264 software preset |
| --- | --- | --- | --- |
| Standard | 1280 × 720 | 15 fps | `veryfast` |
| Raspberry Pi | 960 × 540 | 10 fps | `ultrafast` |

Both profiles preserve the camera's aspect ratio. The Pi profile reduces CPU work and can use more bandwidth. The changing overlay lives in Docker's memory-backed `/dev/shm` to limit SD card writes. No privileged mode or camera device mapping is required.

Encoding runs even when nobody is watching. Check load with `docker stats --no-stream prusa-osd`. If video falls behind, try a lower-resolution camera substream first: FFmpeg still decodes the full input. Then try **Override video size and frame rate** at 640 × 360 and 8 fps.

The Pi profile has been tested in a Linux ARM64 container. Sustained performance and cooling on physical Pi boards remain unverified.

## Manage the container

```sh
docker stop prusa-osd
docker start prusa-osd
```

Closing the settings panel locks it when password protection is enabled. Leave saved credentials blank to keep them. Changing the printer IP, login method or username requires fresh credentials. Printer-only changes keep video running. Camera or video changes reconnect the stream.

**Settings persist** in `/data/settings.json` in the `prusa-osd-settings` volume. To update the image or change port mappings, run `docker stop prusa-osd`, then `docker rm prusa-osd`, and repeat the quick start with the same volume. To start fresh while preserving the old configuration, use a different volume name.

Protect the volume and logs. The settings file can contain plaintext printer and camera credentials. The startup log contains the admin code when one is generated. Docker administrators can inspect container environment variables and FFmpeg arguments.

### Environment settings

Copy [`.env.example`](.env.example) to `.env`, run `chmod 600 .env`, and fill in the values you want Docker to manage. Add `--env-file .env` before the image name in `docker run`. Use unquoted values with plain Docker. Compose reads `.env` automatically.

For example, to start with an API key and the Pi profile, replace both placeholders with your own secrets:

```dotenv
ADMIN_PASSWORD=<your-settings-password>
PRINTER_IP=192.168.1.52
CAMERA_IP=192.168.1.53
PRUSALINK_API_KEY=<your-printer-api-key>
VIDEO_PROFILE=pi
```

**Nonempty environment variables take priority over saved browser settings.** The panel marks those fields as **Managed by Docker**. You can still change the others. Recreate the container after changing `.env`; a restart alone keeps the previous environment. Clear an override to use the saved value or built-in default again. Browser saves keep Docker-provided secrets out of the volume.

| Variable | Value |
| --- | --- |
| `ADMIN_PASSWORD` | Fixed settings password. Leave empty to generate a fresh code at startup. |
| `DISABLE_ADMIN_PASSWORD` | `1` or `true` opens settings without a login. Default: `0`. Setting both this flag and a nonempty `ADMIN_PASSWORD` prevents startup. |
| `PRINTER_IP`, `CAMERA_IP` | Bare IPv4 addresses, as in the settings panel. |
| `CAMERA_URL` | Alternative to `CAMERA_IP`: full `rtsp://` or `rtsps://` URL. Percent-encode reserved characters in the username and password. |
| `PRUSALINK_URL` | Alternative to `PRINTER_IP`: printer base URL, such as `http://printer.local:8080`. Omit `/api/v1/status`. |
| `PRUSALINK_API_KEY` | PrusaLink API key. Clear `PRUSALINK_PASSWORD` when using a key. |
| `PRUSALINK_USER`, `PRUSALINK_PASSWORD` | HTTP Digest login. Leave the API key empty for this method. |
| `VIDEO_PROFILE` | `standard` (default) or `pi`. |
| `WIDTH`, `HEIGHT`, `FPS` | Optional overrides. Use even widths from 320 to 3840, even heights from 180 to 2160, and 1–60 fps. |

Choose one IP or URL per device. If you supply a PrusaLink API key or password, also supply the printer address or have one saved. Docker then controls the printer address and login together so browser edits cannot forward those credentials to another printer.

If Docker overrides just the printer address or username, enter the new login in the browser. The volume keeps one separate login for that override. Removing the override restores the original printer login. Leave a field marked **Saved host** blank to retain a saved hostname.

### Optional Docker Compose

[Compose](compose.yaml) uses the same image, ports and named volume. Choose one launch method per instance. Set `SERVER_IP` in `.env` for LAN viewing. For [INDX metrics](compose.indx.yaml), set `INDX_METRICS_IP` to the Docker host's LAN address. Single-quote values containing `$` in Compose `.env` files.

```sh
# Standard launch
docker compose up -d --build

# Alternative: include the INDX metrics port
docker compose -f compose.yaml -f compose.indx.yaml up -d --build
```

Use `docker compose logs prusa-osd` to find a generated admin code and `docker compose down` to stop the service. Avoid sharing logs or `docker compose config` output.

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| Settings won't unlock | Use `ADMIN_PASSWORD` if set, otherwise use the latest startup code for the running container. Your PrusaLink credentials are separate. |
| **Printer status unavailable** | Run **Test connection**. Check the printer IP, local credentials and network access from Docker. |
| **Waiting for camera** | If the camera is set to WebRTC in Prusa Connect, switch it to **RTSP**. Check the stream path and test the camera feed in VLC over TCP. Prusa OSD retries automatically with delays up to 30 seconds. |
| RTSP works but the browser shows no video | Check UDP 8189 and make sure `SERVER_IP` matches the host address the browser can reach. WebRTC connects directly to that address. |
| Changes to `.env` have no effect | Recreate the container with `--env-file .env`, or rerun `docker compose up -d`. Verify the field appears as **Managed by Docker**. |

## Test without a printer

Run the unit tests with Python 3.11+ and Requests. Browser and streaming tests also need Docker, Playwright and Google Chrome. The streaming tests use host FFmpeg, ffprobe and Tesseract with English data. Free ports 8889/TCP, 8554/TCP, 8189/UDP and 8514/UDP before running them.

```sh
python3 -m venv .venv
.venv/bin/pip install requests playwright
.venv/bin/python -m unittest discover -s tests

docker build -t prusa-osd:local .
.venv/bin/python tests/browser.py
.venv/bin/python tests/smoke.py
.venv/bin/python tests/smoke.py --pi
```

`tests/browser.py` checks first-run setup and persistence across container replacement. The smoke tests run a simulated printer and camera, read the overlay from decoded RTSP frames, verify WebRTC playback and exercise recovery after outages. Run them one at a time. Set `SMOKE_FRAMES` to an existing directory to save sample frames.

## License

[MIT](LICENSE)
