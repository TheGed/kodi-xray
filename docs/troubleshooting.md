# Troubleshooting

## Installing

- **Could not connect to repository** (Kodi X-Ray Repository, right after
  installing it from the zip): restart Kodi and try again. Kodi remembers the
  source's file list from when you browsed it, and until the repository site
  listed its index files too (fixed on 2026-12-12) it refused them without
  asking the server. If it keeps failing after a restart, open
  `https://theged.github.io/kodi-xray/addons.xml.md5` in a browser on the
  same network: if that doesn't load, something on the network (DNS, an ad
  blocker, a VPN) blocks GitHub Pages.
- **Windows: SmartScreen stops KodiXRayServerSetup.exe.** Choose **More info →
  Run anyway**; the program isn't code-signed.
- **Windows server: Kodi can't reach it.** The PC must be awake and its network
  set to **Private** (Windows Settings → Network & internet). The installer
  adds a firewall rule only for private networks. **Kodi X-Ray Server Address
  and Token** (Start menu) says whether the server is running, and **Kodi X-Ray
  Server Log** shows what it did.

## Server installed with the upstream scripts

These notes are for a server installed with the upstream scripts
([`deployment.md`](deployment.md)); messages in Kodi are under
[*Add-on messages*](#add-on-messages).

Run `xrayctl doctor`, then `xrayctl health`. Inspect services with
`systemctl status xray-firewall xray-api` and logs with
`journalctl -u xray-firewall -u xray-api`.

- `401`: Kodi's token does not match the server's. Docker:
  `docker exec xray-api printenv XRAY_API_TOKEN`; systemd: `/etc/xray/xray.env`.
- `422 path does not match`: add the exact Kodi NFS prefix to `path_maps`; do
  not broaden `media.roots`.
- `/ready` reports model missing: rerun `install-models.sh` and verify its
  hashes/manifest.
- Gallery stays empty: Kodi/TMDb supplied no public HTTPS cast images, or
  validation rejected them. Check worker logs without enabling frame storage.
- HDR extraction fails: ensure ffmpeg has `zscale`; the extractor retries the
  frame without tone mapping, which is usable but may reduce recognition.
- Kodi overlay disappears: an incompatible OSD is open, playback resumed, or a
  seek invalidated the result. This is deliberate stale-state protection.
- In the upstream rendering layout, non-linear stretch uses a side panel
  because exact face anchoring is disabled in that mode.

## Panel placement

**Cards** and **Faces** open at the bottom. After you switch styles, the
panel can move to the top when that covers fewer faces.

## Add-on messages

Problems after an X-Ray press appear in amber in the panel, with advice below
when available. In 1.0.7 the panel closes after about four seconds, or ten for a
longer message or one with advice. Press Back to close it sooner. Problems that
occur while the panel is closed appear in a band above it on the next press.
Examples include an unreachable server at playback start, a stopped engine, and
“No face engine for this device.” The start page (open **Kodi X-Ray** from the
add-on list) re-runs the checks and shows the next step.

- **Can't reach your X-Ray server. Check the server address.** Nothing answered
  at *Settings → Setup → Server address*. Check the IP and port (e.g.
  `http://192.168.1.10:8787`), that the server is running (`curl
  http://<server>:8787/api/v1/health`) and that no firewall blocks the port.
- **Your X-Ray server rejected the access token.** *Server access token* must be
  exactly the server's `XRAY_API_TOKEN`. The start page says *Server found, but
  the access token is wrong.* in the same case.
- **Enter your server's access token in Settings.** The token is empty: enter
  `XRAY_API_TOKEN` under *Settings → Setup → Server access token*.
- **The X-Ray server took too long. Try a longer timeout.** Raise *Connection
  timeout (seconds)* (shown at Kodi's *Advanced* settings level, under *Setup → Recognition*). The
  first request for a new title is slower while the cast is fetched.
- **The server can't read this picture source. Set Picture source to Screen capture.**
  The server refused the request. Use *Settings → Playback → Picture source →
  Screen capture*.
- **Can't capture video with MediaCodec (Surface).** Check for updates to the
  Kodi X-Ray Repository and Kodi X-Ray. The Screen capture helper needs Android 8
  or later on ARM and a compatible Kodi 22 build. Some videos restrict capture.
  You can leave Surface on and use *Settings → Playback → Picture source → Video file*
  for a seekable video.
- **Video file enabled.** Automatic switches after two failed screenshots with
  the same decoder. To try again, choose Screen capture. If it used to work,
  please include your Kodi version, device and a debug log with private details
  removed in a [GitHub issue](https://github.com/TheGed/kodi-xray/issues).
- **Couldn't capture the frame.** Kodi gave X-Ray no picture. Pause on the video
  and try again, or use *Picture source: Video file*.
- **The face engine couldn't read the video from Kodi.** With *Picture source:
  Video file* the engine reads the video from Kodi over the home network. A firewall
  on the Kodi device can block that (on Windows, allow Kodi on private networks); so
  can a disc image (ISO) or a stream Kodi can't seek in, such as Live TV or an
  adaptive (HLS/DASH) stream. Use Screen capture for those. Add-on streams that play a file
  from a web link work; a 4K frame takes about 5–8 s.
- **Picture source Video file needs a newer X-Ray server / face engine.** For
  the local engine, use **Settings → Setup → Download or update face engine**.
  On Docker, run `docker compose pull` and then `docker compose up -d`. On
  Windows, open **Check for Kodi X-Ray Server Updates** from the Start menu.
  You can also use Screen capture.
- **No face engine for this device…** No engine build exists for this
  platform (builds exist for Linux and Windows on x86-64, and for Linux on
  64-bit ARM; not for 32-bit ARM such as CoreELEC Amlogic-ng). Set *Where faces are checked* to
  *External engine (your home server)* and use an X-Ray server ([install](install.md)).
- **Face engine didn't start.** Open the add-on and run *Download or update face
  engine*, then try again. The reason is in `engine.log` in the add-on data
  folder: `userdata/addon_data/script.kodi.xray/engine.log`. Port 8789 in use
  by another program is fixed with *Local engine port* (advanced).
- **No one recognised.** No face in the paused frame matched the cast. Pause on
  a clearer, larger face; faces under about 28 px are not detected. **All Cast**
  on the panel still lists everyone.
- **Not enough free space for the face engine…** The engine needs room for the
  download, the unpacked engine and 300 MB left over (the message gives both
  figures). Free some space and run *Download or update face engine* again; the
  old engine keeps working meanwhile.
- **Under 300 MB free: X-Ray is clearing its oldest saved photos to make room.** The
  device is nearly full. Everything X-Ray saves is a cache, so it keeps working: the
  oldest photos and analyses are deleted first and new ones are saved as usual.
- **Check for Updates and See Changelog says it can't reach the update server.** The device can't
  open `https://theged.github.io/kodi-xray/`. Check the internet connection; Kodi's
  own daily repository check will pick up the update later anyway.
- **1/2 Getting cast photos · N of M** can appear while the engine fetches cast
  photos for a new title. Engine 15 fetches photos for up to four people at a
  time. The same bar moves on to **2/2 Matching faces**. While the photos are
  coming in, press **OK** when **Show Now** appears to see the result available
  so far.
