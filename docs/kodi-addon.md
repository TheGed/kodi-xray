# Kodi add-on

`script.kodi.xray` is pure Python: no NumPy, OpenCV, ONNX or native libraries. It is
developed and tested on Kodi 22. Installation and server setup are in
[`install.md`](install.md); messages are explained in
[`troubleshooting.md`](troubleshooting.md#add-on-messages).

## The start page

Open **Kodi X-Ray** from the add-on list to see five rows:

- **Finish Setup** (the next missing step) or **Status** once everything works.
- **How to Use X-Ray**: which key opens X-Ray.
- **Settings**.
- **Storage**: how much the face engine and saved data use and how much space is
  free, with **Clear saved data** and **Remove face engine**.
- **Check for Updates**: compares the installed version with the X-Ray repository.
  If there is a newer one, Kodi fetches it at once; with automatic updates on, Kodi
  installs it, otherwise open the add-on's page and choose **Update**.

## Using the panel

| Key | What it does |
|---|---|
| **F4** / **blue** (your X-Ray key) | Pause and open X-Ray; on the panel, close it and play |
| Arrows | Move between cards and buttons; past the third card the cards turn a page |
| **OK** | On a card: X-Ray Info or a person page (see *When I select a person*) |
| **F1** / **red** | All Cast (in All Cast of an episode: Episode Cast) |
| **F2** / **green** | Switch between Cards and Faces (in All Cast of an episode: Whole Series) |
| **F3** / **yellow** | Show or hide match scores |
| **Back** | Close the panel, or go back one step from X-Ray Info or All Cast |

In **X-Ray Info**, Up and Down scroll a long biography four lines at a time. OK on a
*Known For* title opens it, and the button under the name opens the person in the
add-on chosen in *When I select a person*.

## Settings

Some settings appear only at Kodi's *Advanced* or *Expert* settings level.

**Setup → Recognition**

- *Where faces are checked*: **On this device** (the downloaded engine; Linux or Windows
  on x86-64 such as LibreELEC on a PC, experimental on 64-bit ARM) or **On my home network** (an X-Ray server).
- *TMDb API key or token*: your free TMDb API key or Read Access Token (on this device only).
- *Download or update face engine*: installs the engine (about 135 MB) or updates it.
  It installs only when there is room for it and 300 MB left over.
- *Update face engine automatically*: once a day and after add-on updates, only while
  nothing plays.
- *Clear saved data*, *Remove face engine*: the same as on the start page.
- *Custom engine file* (expert): leave blank to use the downloaded engine.
- *Local engine port* (expert): change only if port 8789 is busy.

**Setup → Home server** (on my home network only)

- *Server address*: with the port, e.g. `http://192.168.1.10:8787`.
- *Server access token*: the server's `XRAY_API_TOKEN`.
- *Connection timeout (seconds)* (expert): how long to wait for a reply.

**Playback → Controls**

- *Current X-Ray button* / *Choose X-Ray button*: F4 or the blue button by default;
  any key or remote button.
- *Panel style button*, *Match score button*: extra keys for these (the panel's own
  buttons always work).
- *Show X-Ray Info first*: **Off**, **Local videos only** or **Always**. When on, OK on
  a card opens X-Ray Info before any person page.
- *When I select a person*: **Auto**, **Kodi library**, **POV**, **Fen**, **Umbrella**,
  **TMDb Helper** or **Nothing**. **Auto** uses the add-on you started the video from,
  and *Person page for local videos* for your own files.
- *Show X-Ray when I pause* (advanced): also open X-Ray on Pause.
- *Pause delay (ms)* (expert): wait this long after pausing.

**Panel → What to show**

- *Panel style*: **Cards** or **Faces**. Either panel moves to the top of the screen
  when that covers fewer faces.
- *Match score*: **Percent** or **Statistics**; *Show match score* turns it on or off.
- *Shortcut keys*: show the colour-button shortcuts as *F1:* labels or coloured edges.
- *Panel opacity*: 50–100%, default 90%.
- *Colours*: **Estuary**, **Violet Dusk**, **Pine Shadow** or **Oxblood**.
- *Face outlines* (advanced): mark only the corners of matched faces.
- *Character names*, *Photos*, *Director and writers*: what the cards show.
- *Progress messages*: notices such as *Analysing faces…*; warnings always show.
- *Count unmatched faces* (advanced): say how many faces weren't identified.
- *Photo cache limit* (expert): how many actor photos the device keeps (default 100).

**Advanced → Compatibility and troubleshooting**

- *Picture source*: **Screen** (default: Kodi captures the paused picture) or **Video
  file**: the face engine reads the paused picture from the video file itself. X-Ray
  hands it the file from Kodi through a small file server of its own, so every source
  Kodi plays from works (SMB, NFS, UPnP, WebDAV, local disks) with the passwords saved in
  Kodi, which never leave it. The engine gets a random address that works only for the
  video playing and never from the internet, and the file server runs only while this
  setting is Video file. Use it where Kodi can't capture the picture. Needs face engine
  13 or later (on a server: an updated server). Not for Live TV or disc images (ISO).
- *Detailed logging*: write every recognition result to the Kodi log.

## Storage

X-Ray keeps the face engine (about 280 MB), up to 100 small actor photos for the
panel, and the engine's database (a few MB: face vectors and portraits). The engine
deletes analyses after 30 days and titles not opened for 180 days. When less than
300 MB is free, X-Ray treats all of it as the cache it is: the oldest is deleted first
(the panel's least recently used photos; in the engine, on this device or on a server,
the oldest analyses, then the titles opened longest ago with their cast photos), and new
data is saved as usual. It says so once per Kodi session.

## For developers

The service watches playback (start, pause, resume, seek, stop). HTTP runs on daemon
threads; the service loop consumes the results and updates the UI. Resume, seek and
stop invalidate the request, so a late answer never reopens an old panel. The X-Ray
key sets the `XRay.Manual` Home window property (`userdata/keymaps/xray.xml`), which
the service polls. The add-on publishes `XRay.Active`, `XRay.State`, `XRay.Count`,
`XRay.Ready` and `XRay.MediaKey`.

Settings are read through a fresh `xbmcaddon.Addon()` each time: an `Addon` object
keeps the values it was created with, so the service's own would miss changes.

Tokens are stored only in Kodi's private add-on profile. Portraits are downloaded with
the same bearer token into `userdata/addon_data/script.kodi.xray/portraits`.
