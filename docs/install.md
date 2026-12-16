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
2. Open Kodi X-Ray. **First Setup** checks which engines your device can run.
   Select **Continue in Kodi** or scan the QR code on the same trusted network.
   With Kodi’s web server off, you can continue with your remote.
3. For **Internal engine**, enter your TMDb API key or Read Access Token and follow
   the installation prompts. For **External engine**, follow the server instructions below.
4. Choose Picture source and shortcut labels, then select **Finish Setup**.
   If you exit early, select **Finish Setup** on the start page to resume.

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

Use the server only on a trusted local network. Keep its port off the internet.
Upgrade the server and all Kodi devices together. An old shared server token
cannot approve a device. Keep your data volume and any existing TMDb credentials.

## Option A: Docker Compose (Linux server, NAS, Proxmox VM)

You need a 64-bit Linux machine with Docker and the Compose plugin
(`docker compose version` prints a version), about 1 GB of free disk and
1 GB of RAM. Tested on Debian 12.

1. In your container manager, use [compose.yaml](../infra/docker/compose.yaml).
   Keep the named volume mounted at `/var/lib/xray`. It holds the server identity,
   password record, device approvals and cache. You can keep an existing `xray.env`
   containing `XRAY_TMDB_TOKEN`. A new installation needs no secrets file.
2. Deploy the stack. If you use a terminal, run `docker compose up -d` in the folder
   containing the compose file.
3. Open **External engine** in First Setup and enter the server address.
   On a trusted network, the first person to set a password during the first
   15 minutes becomes the administrator. If time runs out, restart the container.
   Once a password exists, restarting keeps the owner and approved devices.
4. Enter the TMDb key if asked and approve your Kodi device. Repeat the approval
   for any other Kodi device. Check the connection before playing a video.

**Password recovery** works from an interactive container console.
Run `xrayctl reset-password` inside the running container or
`docker compose exec xray-api xrayctl reset-password` on the host.
Browser sessions end and approved devices stay connected.

To update, pull the image and recreate the container with its existing volume.
If you use Compose, run `docker compose pull` followed by `docker compose up -d`.
Deleting the volume removes your server identity and device approvals.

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
touch /etc/xray/xray.env
chmod 600 /etc/xray/xray.env

# Run once to choose your first server password locally.
runuser -u xray -- /opt/xray/.venv/bin/python -c 'import getpass; from xray.server_auth import AdminPasswordStore; AdminPasswordStore().create_initial_password(getpass.getpass("Server password: "))'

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
2. Run Setup and approve the Windows administrator prompt.
3. Choose a server password. Keep your existing TMDb key or enter one in Setup.
   If you leave the key empty on a new installation, supply it during pairing.
4. Use the address shown by Setup to connect your Kodi device.

In the Start menu (type *Kodi X-Ray*):

- **Kodi X-Ray Server Address**: what to enter in Kodi, and whether
  the server is running;
- **Stop Kodi X-Ray Server**: stops it until you start it again, also after a
  restart;
- **Start Kodi X-Ray Server**: starts it, and with Windows again;
- **Check for Kodi X-Ray Server Updates**: downloads and installs a newer
  version if there is one, keeping the TMDb key and saved data.
- **Reset Kodi X-Ray Server Password** lets an administrator change a forgotten password.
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

For the first password-based upgrade, open the installer interactively.
Silent installation stops if a first password is required. For later updates
use **Check for Kodi X-Ray Server Updates**.

Kodi on the same Windows PC doesn't need this: it uses *Internal engine (this device)*.

## Connecting the add-on to your server

1. Choose **External engine** in First Setup. Enter the server address, for
   example `192.168.1.10:8787`. X-Ray uses HTTPS for the server connection.
2. Check that the server is yours before entering its password. The built-in
   certificate is self-signed. Browsers may display a certificate warning.
   If you cannot verify the certificate, stop and check the server identity.
   Administrators can configure their own certificate using `XRAY_TLS_CERT`
   and `XRAY_TLS_KEY`.
3. Approve the requested device. Open **Settings → Setup → Test connection**
   to check the connection. Each Kodi device has a separate approval.

### Using your phone

The QR code opens the Web UI on your Kodi device. You can also find its
address on the Settings row of the X-Ray start page when Kodi’s web server
is enabled. Check **Kodi → Settings → Services → Control** for the port
and login settings. Keep access on a trusted network. Kodi’s own web server
may use plain HTTP. Approve the number shown on your phone in Kodi.
Use the same browser tab to open Server Setup, then return to Kodi X-Ray.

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
