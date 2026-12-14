# Installing Kodi X-Ray

When you press the X-Ray button, Kodi pauses and the engine checks the paused
frame against the title’s cast. **Automatic** is the default for new installs.
**Screen capture** takes a screenshot. If capture is unavailable, X-Ray tries
**Video file**, which opens the video at its source through Kodi.

On supported Android devices you can leave **MediaCodec (Surface)** on.
If you used Video file before, your choice is preserved. To try the new capture
method, open **Settings → Playback → Picture source** and choose **Screen capture**
or **Automatic**. See [Android capture options](troubleshooting.md#add-on-messages).

## Most users: nothing to install but the add-on

1. Add the repository and install **Kodi X-Ray** (see the README).
2. Open the add-on. The start page shows **Finish Setup** until everything is
   ready:
   - enter your own free [TMDb API key](https://www.themoviedb.org/settings/api)
     (the short API Key or the long API Read Access Token);
   - download the face engine (about 110 MB, checked with SHA-256).
3. Play something and press **F4** or the **blue** button (change it under
   *Settings → Playback → Choose X-Ray button*).

The **Internal engine (this device)** runs inside the Kodi device. It needs
Linux or Windows 10/11 on x86-64 (LibreELEC, a Linux desktop or a
Windows PC), about 400 MB of free RAM and about 650 MB of free space while the
engine installs (about 227 MB once installed). The engine only listens on the device
itself, so there is nothing to open in a firewall.

**64-bit ARM (should work, testing welcome).** LibreELEC 12 or newer on a Raspberry Pi 4 or 5 and
CoreELEC Amlogic-no boxes get an ARM engine. It passes the same tests on GitHub's
ARM machines but has not been tried on a real ARM Kodi box yet; a Pi with 2 GB of
RAM or more is advised. CoreELEC Amlogic-ng and Raspberry Pi 2/3 run 32-bit ARM
and have no engine; macOS has none yet either.

## Android, Fire TV, Apple TV and 32-bit ARM boxes: a server on your network

Android does not let apps run downloaded programs, so these devices use
**Settings → Setup → Where faces are checked → External engine (your home server)** to run the
engine on another machine. Screen capture sends the paused picture to the server.
Video file sends a private address the server uses to read the frame through
Kodi. The original stream URL stays in Kodi. The easiest option is a Windows
PC ([Option C](#option-c-windows-pc)). On a Linux server, NAS or Proxmox VM,
use Docker (Option A).

Options A and B use two secrets (the Windows installer makes and stores them itself):

- `XRAY_API_TOKEN`: any random string of at least 24 characters. Enter the same
  value as *Server access token* in the add-on. `openssl rand -hex 12` makes one
  of exactly 24 characters, only digits and the letters a–f, so it's easy to
  type on a remote (or `python3 -c "import secrets; print(secrets.token_hex(12))"`).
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
   XRAY_API_TOKEN=$(openssl rand -hex 12)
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
   inside) and starts one container. While nothing is asked it holds only a
   small listener; the engine starts at the first request and stops 2 minutes after the last.

   ```bash
   docker compose up -d
   ```

   Prefer to build it yourself? Clone the repository and run
   `docker compose up -d --build` in `infra/docker`.

4. **Check it.** The `xray-api` container should be
   `Up` (since 1.2.0 there is no `xray-worker` container: remove it from an older
   compose file), and the health check should answer:

   ```bash
   docker compose ps
   curl http://localhost:8787/api/v1/health
   ```

5. **Connect Kodi.** In the add-on: *Settings → Setup → Where faces are checked →
   External engine (your home server)*. Enter `http://<server IP>:8787` as **Server address**
   and the `XRAY_API_TOKEN` from step 2 as **Server access token**. The start
   page should show **Ready**. See [Entering the token](#entering-the-token)
   for ways to avoid typing it on a remote.

   Lost it? On the server, this shows it, however the containers were started
   (Compose, Portainer, Komodo):

   ```bash
   docker exec xray-api printenv XRAY_API_TOKEN
   ```

**Configuration.** `xray.yaml` in the same folder holds the settings; the
defaults suit screen mode. After changing it, run `docker compose restart`.

**Logs.** `docker compose logs -f xray-api`.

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

cp /opt/xray/src/infra/systemd/xray-api.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now xray-api  # the gallery worker runs inside it since 1.2.0
```

`infra/systemd/xray-firewall.service` and `infra/config/nftables.conf` are
optional. They limit port 8787 to private networks; edit the address ranges
first.

## Option C: Windows PC

Windows 10 or 11, 64-bit (x86-64). The PC has to be on, not asleep, when you
press the X-Ray key.

1. Download [**KodiXRayServerSetup.exe**](https://github.com/TheGed/kodi-xray/releases/latest/download/KodiXRayServerSetup.exe).
2. Run it and answer **Yes** when Windows asks for permission. If SmartScreen
   says it protected your PC, click **More info → Run anyway**: the program
   isn't code-signed.
3. Paste your TMDb key when asked, then **Install**.

At the end it shows the **Server address** and the **Server access token**
(also copied to the clipboard). Enter them in Kodi as below.

In the Start menu (type *Kodi X-Ray*):

- **Kodi X-Ray Server Address and Token**: what to enter in Kodi, and whether
  the server is running;
- **Stop Kodi X-Ray Server**: stops it until you start it again, also after a
  restart;
- **Start Kodi X-Ray Server**: starts it, and with Windows again;
- **Check for Kodi X-Ray Server Updates**: downloads and installs a newer
  version if there is one, keeping the TMDb key, token and saved data;
- **Kodi X-Ray Server Log**;
- **Uninstall Kodi X-Ray Server**, also in Windows Settings → Apps. It asks
  before deleting the saved data.

What it sets up:

- the engine in `C:\Program Files\Kodi X-Ray Server` and its data (cast photos,
  database, keys, `server.log`) in `C:\ProgramData\Kodi X-Ray Server`;
- a Task Scheduler task, *Kodi X-Ray Server*, that starts it with Windows
  before anyone signs in and restarts it if it stops;
- a firewall rule for that program only, port 8787, from your local network
  only. The network must be set to **Private** in Windows Settings; the
  address window warns when it's Public.

To update, use **Check for Kodi X-Ray Server Updates**, or run a newer setup
over it and leave the TMDb key empty to keep it. The token stays the same, so
Kodi needs no change.

Kodi on the same Windows PC doesn't need this: it uses *Internal engine (this device)*.

## Connecting the add-on to your server

In Kodi: open **Kodi X-Ray → Settings → Setup**:

- **Where faces are checked**: *External engine (your home server)*
- **Server address**: `http://<server>:8787`
- **Server access token**: the `XRAY_API_TOKEN` value

The start page then shows *Ready · Faces checked on your server*.

### Entering the token

You enter it once; Kodi keeps it. Where to find it:

- **Windows server:** Start menu → **Kodi X-Ray Server Address and Token**. It
  is also copied to the clipboard.
- **Docker:** `docker exec xray-api printenv XRAY_API_TOKEN` on the server.
- **Python + systemd:** `XRAY_API_TOKEN` in `/etc/xray/xray.env`.

To skip typing it with a remote, open the *Server access token* field so
Kodi's keyboard is on screen, then send the text from:

- a phone remote app such as Kore, Kodi's official remote for Android: choose
  **Send Text** in its menu and paste the token (copy it on the phone from the
  server's address window, a chat or a note);
- a USB keyboard plugged into the Kodi device.

## Using it

During video, press the X-Ray key. Kodi pauses and the panel opens immediately
with a progress bar. With crew enabled, directors and writers appear as their
credits arrive, and the results fill the same panel. While cast photos are
coming in, press **OK** when **Show Now** appears to see the result available
so far.

Use the arrow keys to choose an actor or crew member. In Cards, press Left or
Right at the edge of either section to turn its page, or click the on-screen
arrows. **Settings → Playback → Show X-Ray Info first** controls whether OK on
a person opens X-Ray Info first or goes straight to the destination chosen in
**Person page**. Press Back to close the panel, or press the X-Ray key or Play
to continue watching.
