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
engine installs (about 212 MB once installed). The engine only listens on the device
itself, so there is nothing to open in a firewall.

**64-bit ARM (should work, testing welcome).** LibreELEC 12 or newer on a Raspberry Pi 4 or 5 and
CoreELEC Amlogic-no boxes get an ARM engine. It passes the same tests on GitHub's
ARM machines but has not been tried on a real ARM Kodi box yet; a Pi with 2 GB of
RAM or more is advised. CoreELEC Amlogic-ng and Raspberry Pi 2/3 run 32-bit ARM
and have no engine; macOS has none yet either.

**Android TV, Google TV, Fire TV, Nvidia Shield, phones and tablets.** The Internal engine needs
Android 10 or later, an ARM processor and about 550 MB of free space while it installs. It takes
121 MB with 32-bit Kodi and 147 MB with 64-bit Kodi. Android doesn’t back it up, and other apps
can’t open it: it is kept in Kodi’s private folder. Removing the X-Ray add-on leaves it there, so
choose **Remove Internal engine** in Settings first. Uninstalling Kodi removes both.

## Apple TV, macOS and 32-bit ARM Linux boxes: a server on your network

These devices have no Internal engine yet. Other devices can use a server too: it is faster than a TV
with a slow processor. Choose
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
4. Enter the server password, then your TMDb key if asked. Select **Connect**.
   In **Settings → Setup → Manage servers**, you can name saved servers and switch
   between them. The Web UI uses your Kodi web login. If Kodi uses HTTP, credentials
   travel unencrypted between your browser and Kodi. Use a trusted network.

**CPU.** The `cpus:` line limits how much CPU time the server gets. The default, 2, is enough.
Use a whole number no higher than the machine's CPU count: Docker won't start the container
otherwise, so on a 1-CPU machine set `cpus: 1`. With 4 or more free cores (a Raspberry Pi 4 or 5
has 4), 3 or 4 makes each press of the X-Ray button faster. The engine uses at most 4 CPUs, so a
higher number does nothing. It only uses CPU while it answers a press or prepares cast photos, and
cast photos prepared in the background use one CPU.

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
3. Open **Kodi X-Ray Server** from the Start menu. Set the first password in the app.
   If you already set one, your password and linked devices carry over.
4. Copy the address from **Overview**. In Kodi, enter the address and server password.
   Add a TMDb key in **Access** or when Kodi asks for it.

The **Kodi X-Ray Server** app replaces the old Start menu shortcuts. Closing the app
leaves the server running. Use **Overview** to start or stop the server and rename
linked devices. **Active** means the device contacted this server in the last two minutes.
Use **Access** to reset the password, **Updates** to check for updates and **Logs**
to see recent events. Uninstall from Windows Settings → Apps.

What it sets up:

- the engine in `C:\Program Files\Kodi X-Ray Server` and its data (cast photos,
  database, keys, `server.log`) in `C:\ProgramData\Kodi X-Ray Server`;
- a Task Scheduler task, *Kodi X-Ray Server*, that starts it with Windows
  before anyone signs in and restarts it if it stops;
- a firewall rule for that program only, port 8787, from your local network
  only. Set the network to **Private** in Windows Settings.

If the server needs a password after installation, open **Kodi X-Ray Server**
to create one. The server stays stopped until you finish setup.

Kodi on the same Windows PC doesn't need this: it uses *Internal engine (this device)*.

## Connecting the add-on to your server

1. Choose **External engine** in First Setup. Enter the server address, for
   example `192.168.1.10:8787`. X-Ray uses HTTPS for the server connection.
2. Check the address before entering the server password. Select **Connect**.
   If the server needs a TMDb key, enter it when asked. The add-on remembers the
   server identity and the connection for this Kodi device.
3. Use **Settings → Setup → Test connection** to check it before playing a video.

## Using a phone

Scan the QR code in First Setup or on the X-Ray start page in Estuary.
The **Settings** row also shows the Web UI address. Use the credentials
configured in **Kodi → Settings → Services → Control**. There is no additional
TV approval. If you turn off Kodi web authentication, anyone who can reach
the Kodi web server can access X-Ray settings. Keep it on a trusted network.
Kodi may use plain HTTP between the phone and Kodi.
You can set up Docker and switch between saved servers in this same page.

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
