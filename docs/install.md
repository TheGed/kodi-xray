# Installing Kodi X-Ray (screen mode)

When you press the X-Ray button, Kodi pauses, captures the paused video frame
and has it checked against the title's cast. This works the same for library
files, add-on streams and debrid links; the stream URL never leaves the Kodi
device.

## Most users: nothing to install but the add-on

1. Add the repository and install **Kodi X-Ray** (see the README).
2. Open the add-on. The start page shows **Finish Setup** until everything is
   ready:
   - enter your own free [TMDb API key](https://www.themoviedb.org/settings/api)
     (the short API Key or the long API Read Access Token);
   - download the face engine (about 135 MB, checked with SHA-256).
3. Play something and press **F4** or the **blue** button (change it under
   *Settings → Playback → Choose X-Ray button*).

This **On this device** mode runs the engine inside the Kodi device. It needs
Linux on x86-64 (LibreELEC, CoreELEC on x86, Linux desktop), about 400 MB of
free RAM and about 750 MB of free space while the engine installs (280 MB once
installed). Builds for ARM, Windows and macOS are not published yet.

## Android, Fire TV, Apple TV and ARM boxes: a server on your network

Android does not let apps run downloaded programs, so these devices use
**Settings → Setup → Where faces are checked → On my home network**: the engine runs
on another machine (a Linux server, NAS, Proxmox VM or a Windows PC) and the
add-on only sends the paused frame to it. Pick one of the options below.

Every server option uses two secrets:

- `XRAY_API_TOKEN`: any random string of at least 24 characters. Enter the same
  value as *Server access token* in the add-on. Generate one with
  `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`.
- `XRAY_TMDB_TOKEN`: your TMDb API key or read access token.

## Option A: Docker Compose (Linux server, NAS, Proxmox VM)

You need a 64-bit Linux machine with Docker and the Compose plugin
(`docker compose version` prints a version), about 1 GB of free disk and
1 GB of RAM. Tested on Debian 12.

1. **Get the two files.** Make a folder and download the compose file and
   the settings file into it:

   ```bash
   mkdir -p ~/kodi-xray && cd ~/kodi-xray
   curl -fsSLO https://raw.githubusercontent.com/TheGed/kodi-xray/main/infra/docker/compose.yaml
   curl -fsSLO https://raw.githubusercontent.com/TheGed/kodi-xray/main/infra/docker/xray.yaml
   ```

2. **Create the secrets file** `xray.env` next to `compose.yaml`. The API
   token is a password you make up; the add-on sends it with every request.

   ```bash
   cat > xray.env <<EOF
   XRAY_API_TOKEN=$(openssl rand -hex 24)
   XRAY_TMDB_TOKEN=<your TMDb API key or read access token>
   EOF
   chmod 600 xray.env
   cat xray.env   # note the XRAY_API_TOKEN value for step 5
   ```

   Use your own TMDb key from
   [themoviedb.org](https://www.themoviedb.org/settings/api); each user needs
   their own.

3. **Start it.** Docker downloads the ready-made image
   `ghcr.io/theged/kodi-xray` (about 650 MB unpacked, with the two face models already
   inside) and starts two containers.

   ```bash
   docker compose up -d
   ```

   Prefer to build it yourself? Clone the repository and run
   `docker compose up -d --build` in `infra/docker`.

4. **Check it.** Both containers (`xray-api` and `xray-worker`) should be
   `Up`, and the health check should answer:

   ```bash
   docker compose ps
   curl http://localhost:8787/api/v1/health
   ```

5. **Connect Kodi.** In the add-on: *Settings → Setup → Where faces are checked →
   On my home network*. Enter `http://<server IP>:8787` as **Server address**
   and the `XRAY_API_TOKEN` from step 2 as **Server access token**. The start
   page should show **Ready**.

**Configuration.** `xray.yaml` in the same folder holds the settings; the
defaults suit screen mode. After changing it, run `docker compose restart`.

**Logs.** `docker compose logs -f xray-api xray-worker`.

**Updating.** A new image is published with every engine release:

```bash
docker compose pull && docker compose up -d
```

Or let a tool do it: Watchtower, or *Auto update* on the stack in Komodo or
Portainer.

The face database and the cast photos live in the `xray-data` volume, so
they survive updates.

**Running it from Portainer, Komodo or a similar tool.** Create a stack from
`infra/docker/compose.yaml` and put `xray.env` and `xray.yaml` next to it.
Turn on the tool's image polling / auto update to follow new releases.

**Removing it.** `docker compose down -v` stops the containers and deletes
the data volume.

## Option B: Python + systemd (Debian, Ubuntu, Raspberry Pi OS 64-bit)

No containers. Run as root:

```bash
apt install -y python3-venv curl
useradd --system --home /var/lib/xray xray
install -d -o xray -g xray -m 0750 /var/lib/xray /etc/xray
git clone <this repository> /opt/xray/src
python3 -m venv /opt/xray/.venv
/opt/xray/.venv/bin/pip install /opt/xray/src
sh /opt/xray/src/infra/provisioning/install-models.sh /var/lib/xray/models
chown -R xray:xray /var/lib/xray

# Same settings as the Docker image, with the models in /var/lib/xray/models.
sed 's#/opt/xray/models#/var/lib/xray/models#' \
  /opt/xray/src/infra/docker/xray.yaml > /etc/xray/xray.yaml
printf 'XRAY_API_TOKEN=%s\nXRAY_TMDB_TOKEN=%s\n' '<token>' '<tmdb token>' > /etc/xray/xray.env
chmod 600 /etc/xray/xray.env

cp /opt/xray/src/infra/systemd/xray-api.service \
   /opt/xray/src/infra/systemd/xray-worker.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now xray-api xray-worker
```

`infra/systemd/xray-firewall.service` and `infra/config/nftables.conf` are
optional. They limit port 8787 to private networks; edit the address ranges
first.

## Option C: Windows (for Kodi on a Windows PC, or a Windows server)

Install Python 3.12 from python.org, then in PowerShell:

```powershell
git clone <this repository> C:\kodi-xray
cd C:\kodi-xray
py -3.12 -m venv .venv
.venv\Scripts\pip install .
New-Item -ItemType Directory -Force C:\kodi-xray\data\models | Out-Null
$models = @{
  "face_detection_yunet_2023mar.onnx" = "https://huggingface.co/opencv/face_detection_yunet/resolve/main/face_detection_yunet_2023mar.onnx"
  "face_recognition_sface_2021dec.onnx" = "https://huggingface.co/opencv/opencv_zoo/resolve/main/models/face_recognition_sface/face_recognition_sface_2021dec.onnx"
}
foreach ($name in $models.Keys) { Invoke-WebRequest $models[$name] -OutFile "C:\kodi-xray\data\models\$name" }
Get-FileHash C:\kodi-xray\data\models\*.onnx
```

Compare the hashes with `infra/provisioning/install-models.sh`. Copy
`infra\docker\xray.yaml` to `C:\kodi-xray\data\xray.yaml` and change
`model_dir` to `C:/kodi-xray/data/models` and the database `path` to
`C:/kodi-xray/data/xray.db`. Then start both processes:

```powershell
$env:XRAY_CONFIG = "C:\kodi-xray\data\xray.yaml"
$env:XRAY_API_TOKEN = "<token>"
$env:XRAY_TMDB_TOKEN = "<tmdb token>"
Start-Process .venv\Scripts\xray-worker.exe
.venv\Scripts\uvicorn.exe xray.api.app:app --host 127.0.0.1 --port 8787
```

To start it at logon, put those lines in a `.ps1` file and add it to Task
Scheduler. Use `--host 127.0.0.1` when Kodi runs on the same PC and
`0.0.0.0` when other Kodi devices should reach it.

## Connecting the add-on to your server

In Kodi: open **Kodi X-Ray → Settings → Setup**:

- **Where faces are checked**: *On my home network*
- **Server address**: `http://<server>:8787`
- **Server access token**: the `XRAY_API_TOKEN` value

The start page then shows *Ready · Faces checked on your server*.

## Using it

During video, press the X-Ray key. Kodi pauses at once and shows who is on
screen. Use the arrows to choose a person or crew member, OK to open their
page (set under *Settings → Playback → When I select a person*: your Kodi library, POV, Fen, Umbrella or TMDb Helper), Back to close, and the X-Ray key or Play to
continue watching.
