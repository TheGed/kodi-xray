# Troubleshooting

Run `xrayctl doctor`, then `xrayctl health`. Inspect services with
`systemctl status xray-firewall xray-api xray-worker` and logs with
`journalctl -u xray-firewall -u xray-api -u xray-worker`.

- `401`: Kodi token does not match `/etc/xray/xray.env`.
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
- Non-linear stretch shows a side panel: exact face anchoring is intentionally
  disabled in that mode.

## Add-on messages

These appear as notices in Kodi (*No one recognised* on the panel itself). The add-on's start page (open
**Kodi X-Ray** from the add-on list) re-runs the checks and shows the next step.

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
  timeout (seconds)* (an advanced setting under *Setup → Home server*). The
  first request for a new title is slower while the cast is fetched.
- **The server can't read this picture source. Set Picture source to Screen.**
  *Video file on the server* needs the server to see the file through NFS.
  For streams and most setups use *Settings → Advanced → Picture source →
  Screen*.
- **No face engine for this device…** No engine build exists for this
  platform (only Linux x86-64 is published). Set *Where faces are checked* to
  *On my home network* and use an X-Ray server ([install](install.md)).
- **Face engine didn't start.** Open the add-on and run *Download or update face
  engine*, then try again. The reason is in `engine.log` in the add-on data
  folder: `userdata/addon_data/script.kodi.xray/engine.log`. Port 8789 in use
  by another program is fixed with *Local engine port* (advanced).
- **No one recognised.** No face in the paused frame matched the cast. Pause on
  a clearer, larger face; faces under about 28 px are not detected. *All cast*
  on the panel still lists everyone.
