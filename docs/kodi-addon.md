# Kodi add-on

`script.kodi.xray` (version 0.9.3) is pure Python: no NumPy, OpenCV, ONNX or
native libraries. It is developed for Kodi 22. Installation and server setup are in
[`install.md`](install.md); error messages are explained in
[`troubleshooting.md`](troubleshooting.md#add-on-messages).

Opening the add-on from the add-on list shows its start page: **Finish setup**
(the next missing step) or **Status**, the X-Ray button, **How to use X-Ray**
and **Settings**.

## Settings

Some settings appear only at Kodi's *Advanced* or *Expert* settings level.

**Setup → Recognition**

- *Where faces are checked*: **On this device** (the downloaded engine; Linux
  x86-64 such as LibreELEC on a PC) or **On my home network** (an X-Ray server).
- *TMDb API key or token*: your free TMDb API key or Read Access Token (on this device only).
- *Download or update face engine*: installs the engine (about 135 MB) or updates it.
- *Custom engine file* (advanced): leave blank to use the downloaded engine.
- *Local engine port* (advanced): change only if port 8789 is busy.

**Setup → Home server** (on my home network only)

- *Server address*: with the port, e.g. `http://192.168.1.10:8787`.
- *Server access token*: the server's `XRAY_API_TOKEN`.
- *Connection timeout (seconds)* (advanced): how long to wait for a reply.

**Playback → Controls**

- *Current X-Ray button* / *Choose X-Ray button*: F5 by default; any key or a remote colour button.
- *Panel style button* / *Choose panel style button*: an extra key for the style (Menu/C always works).
- *Match score button* / *Choose match score button*: an extra key for the score (the Score button always works).
- *When I select a person*: what OK opens: Auto, Kodi library, POV, Fen, Umbrella, TMDb Helper or Nothing.
- *Person page for local videos*: what Auto uses for your own files and library.
- *Show X-Ray when I pause*: also open X-Ray on Pause.
- *Pause delay (ms)* (advanced): wait this long after pausing.

**Panel → What to show**

- *Panel style*: **Cards** or **Faces (cards next to each face)**. Either panel moves to the top of
  the screen when that covers fewer faces.
- *Match score*: **Percent** or **Statistics**. *Show match score* turns it on or off (so does the Score button).
- *Panel opacity*: 50–100 %, default 90 %.
- *Face outlines*: mark the corners of matched faces.
- *Character names*, *Photos*, *Director and writers*: what the cards show.
- *Count unmatched faces*: show how many faces weren't identified.
- *Photo cache limit* (advanced): how many actor photos are kept on the device (default 100).

**Advanced → Compatibility and troubleshooting**

- *Picture source* (on my home network only): **Screen** (default) or
  **Video file on the server** (the upstream NFS mode).
- *Detailed logging*: write every recognition result to the Kodi log.

## For developers

The service watches playback (start, pause, resume, seek, stop). HTTP runs on
daemon threads; the service loop consumes the results and updates the UI.
Resume, seek and stop invalidate the request, so a late answer never reopens
an old panel. The X-Ray key sets the `XRay.Manual` Home window property
(`userdata/keymaps/xray.xml`), which the service polls. The add-on publishes
`XRay.Active`, `XRay.State`, `XRay.Count`, `XRay.Ready` and `XRay.MediaKey`.

Tokens are stored only in Kodi's private add-on profile. Portraits are
downloaded with the same bearer token into
`userdata/addon_data/script.kodi.xray/portraits`.
