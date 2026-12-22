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
- **Storage**: how much the Internal engine and saved data use and how much space is
  free, with **Clear saved data** and **Remove Internal engine**.
- **Check for Updates and See Changelog**: compares the installed version with the X-Ray
  repository and shows the changelog: the installed one when it is up to date, or what is
  new in the newer version (read from GitHub) before Kodi installs it.
  If there is a newer one, Kodi fetches it at once; with automatic updates on, Kodi
  installs it, otherwise open the add-on's page and choose **Update**.

## Using the panel

| Key | What it does |
|---|---|
| **F4** / **blue** (your X-Ray key) | Pause and open X-Ray; on the panel, close it and play |
| Arrows | Move between cards and buttons |
| **OK** | On a card: X-Ray Info or a person page (see *Person page*) |
| **F1** / **red** | All Cast (in All Cast of an episode: Episode Cast; in X-Ray Info: Info) |
| **F2** / **green** | Switch between Cards and Faces (in All Cast of an episode: Whole Series; in X-Ray Info: Photos) |
| **F3** / **yellow** | Show or hide match scores |
| **Back** | Close the panel, or go back one step from X-Ray Info or All Cast; while X-Ray works, cancel |

Cards shows up to four actors and three crew members in one row. Left or Right at
a section's row edge turns its page when there is another one. Pressing Left to go
back a page lands on its last card. Clicking an on-screen arrow also turns the
page and selects its first card.

The panel opens at the bottom as soon as you press the X-Ray key. Engine 15 sends
the directors and writers at playback start. With crew enabled, they appear on the
right, even if the credits arrive while the panel is still loading. Long names
can wrap after a hyphen.

The status line and bar show the work as it happens (*Capturing picture…*,
*Finding faces…*, *Matching faces · 2 of 3*). When cast photos are still coming in,
the same bar can show *1/2 Getting cast photos · 6 of 9* and *2/2 Matching faces*.
Result cards, buttons and page arrows appear in the same panel. Each selectable
control has a pre-drawn focus outline that switches in one frame. Problems appear
in amber with advice below when available.

In **X-Ray Info**, Up and Down scroll a long biography four lines at a time. OK on a
*Known For* title opens it, and the button under the name opens the person in the
add-on chosen in *Person page*.

The card always opens on **Info**. To see every photo X-Ray saved for that person,
open the **Photos** tab with F2 or the green button, or press Up, then OK. Press F1
or the red button to return to **Info**.

Actor photos appear in one row and character photos in another. Each photo lists
its source (TMDb, TVmaze or TheTVDB). Character photos also list the movie or TV
show where X-Ray uses them. **Not Used** means X-Ray found no clear face in the
photo. Press OK to enlarge a photo, Left or Right to browse, and Back to return.
The **Photos** tab requires engine 31 or newer.

## Settings

Three tabs: **Setup**, **Playback** and **Panel**. Everything is shown at Kodi's default
settings level. Three settings that can stop X-Ray working when changed blindly appear only
at the *Advanced* level (the gear at the bottom left of the settings window): *Connection
timeout*, *Custom engine file* and *Local engine port*.

**Setup → Recognition**

- *Where faces are checked*: **Internal engine (this device)** (the downloaded engine; Linux or Windows
  on x86-64 such as LibreELEC on a PC, or Android 10 and later on ARM; 64-bit ARM Linux should work, testing welcome) or **External engine (your home server)** (an X-Ray server).
- For an External engine, enter the *Server address* (for example `192.168.1.10:8787`).
  Approve this device and use *Test connection* to check the server.
  *Connection timeout (seconds)* controls how long X-Ray waits for a reply.
- Internal engine: *TMDb API key or token* (your free TMDb API key or Read Access Token),
  *Download or update Internal engine* (about 100 MB, less on Android; it installs only when there is room for
  it and 300 MB left over), *Update Internal engine automatically* (once a day and after add-on
  updates, only while nothing plays), *Remove Internal engine*, *Custom engine file* (advanced:
  leave blank to use the downloaded engine) and *Local engine port* (advanced: change only
  if port 8789 is busy).

**Setup → Storage**

- *Clear saved data*: the same as on the start page.
- *Cache size on this device (MB)* (engine on this device) or *Cache size on the server (MB)*
  (engine on a server): how much X-Ray keeps there (cast photos, face data, results), 100 MB by
  default, from 20 to 200 MB on this device and 10 to 200 MB on a server (about 150 movies and TV shows fit in 100 MB). When it is full the oldest titles go first, the one on screen
  stays. It can never be more than the free space: the engine answers what it set and the
  setting shows that. A server's limit is shared by every Kodi device that uses it; each one
  shows the server's value when it starts. Needs engine 16 (an older server keeps no
  limit). With the engine on this device, a tenth of it is for the panel's photos; with a
  server they keep 10 MB here.

**Setup → Troubleshooting**

- *Detailed logging*: write every recognition result to the Kodi log.

**Playback → Picture**

- *Picture source* defaults to **Automatic** on new installs. Updating keeps your choice.
  **Screen capture** takes a screenshot, including with MediaCodec (Surface) on supported
  Android devices. If capture fails, Automatic tries **Video file**. After two failed
  screenshots it remembers Video file for that decoder and those Kodi and add-on versions.
  Network errors, engine errors and the number of matches have no effect on this choice.
  With **Video file**, the engine reads the paused frame through Kodi
  from a seekable library file. Kodi uses its saved passwords for sources such as
  SMB, NFS and WebDAV. The engine gets a random, private address for the playing
  video. The add-on keeps up to three Kodi file handles open and up to 32 MB of the
  video in memory (the header and index FFmpeg reads for every frame), and reads the
  start and end of a new video ahead, 10 s after it starts. Video file needs engine 13 or later, on the
  device or on a server. It can help on Android with MediaCodec (Surface) enabled.
  It also reads add-on streams that play a video file from a web link (a 4K frame
  takes about 5–8 s). For Live TV, disc images
  (ISO) and adaptive (HLS/DASH) streams, use Screen capture.

**Playback → Open X-Ray**

- *Current X-Ray button* / *Choose X-Ray button*: F4 or the blue button by default;
  any key or remote button.
- *Show X-Ray when I pause*: also open X-Ray on Pause.
- *Pause delay (ms)*: wait this long after pausing (shown when the above is on).

**Playback → Panel buttons**

- *Current panel style button*, *Current match score button*: extra keys for these (the
  panel's own buttons always work).
- *Shortcut labels*: show the colour-button shortcuts as *F1:* labels or coloured edges.

**Playback → When I select a person**

- *Show X-Ray Info first*: **Off**, **Local videos only** or **Always**. When on, OK on
  a card opens X-Ray Info before any person page.
- *Person page*: **Auto**, **Kodi library**, **POV**, **Fen**, **Umbrella**,
  **TMDb Helper** or **Nothing**. **Auto** uses the add-on you started the video from,
  and *Person page for local videos* for your own files.

**Panel → Appearance**

- *Panel style*: **Cards** or **Faces**. The panel opens at the bottom. The answer moves it to the
  top when the bottom would hide a quarter or more of a face and the top covers fewer faces;
  after F2 either style takes whichever place covers fewer faces.
  **Faces** takes up to eight people. Each card stands near its own face, never beside someone
  else's, joined to it by a thin line that crosses no face, card or other line; when a face fills
  the picture, its card goes to the left end of the panel, still joined by its line. With more
  than eight people the panel uses **Cards**.
- *Panel opacity*: 50–100%, default 90%.
- *Colours*: **Estuary**, **Violet Dusk**, **Pine Shadow** or **Oxblood**.

**Panel → Card details**

- *Character names*, *Photos*, *Director and writers*: what the cards show.

**Panel → Recognition feedback**

- *Show match score* turns the score on or off; *Match score format* is **Percent** or
  **Statistics**.
- *Face outlines*: mark only the corners of matched faces.
- *Count unmatched faces*: say how many faces weren't identified.

## Storage

X-Ray keeps the Internal engine (about 212 MB), up to 100 small actor photos for the
panel, and the engine's database (a few MB: face vectors and portraits). The engine
deletes analyses after 30 days and titles not opened for 180 days. When less than
300 MB is free, X-Ray treats all of it as the cache it is: the oldest is deleted first
(the panel's least recently used photos; in the engine, on this device or on a server,
the oldest analyses, then the titles opened longest ago with their cast photos), and new
data is saved as usual. It says so once per Kodi session, on the panel.

## For developers

The service watches playback (start, pause, resume, seek, stop). HTTP runs on daemon
threads; the service loop consumes the results and updates the UI. Resume, seek and
stop invalidate the request, so a late answer never reopens an old panel. The X-Ray
key sets the `XRay.Manual` Home window property (`userdata/keymaps/xray.xml`), which
the service polls. The add-on publishes `XRay.Active`, `XRay.State`, `XRay.Count`,
`XRay.Ready` and `XRay.MediaKey`.

In `overlay.py`, the results reuse the loading panel's controls where they share
the same position. Result cards, buttons and page arrows are added to that panel.
Each selectable control gets its own outline when drawn. One Kodi property
change switches which outline is visible in the same frame. The service steps
every 40 ms while the panel is up, and the bar changes width at most once a step.
Engine 15 reports recognition steps at `/api/v1/xray/progress/{id}` and cast photo
counts at `/api/v1/media/{key}/gallery`. The `session/start` response supplies the
crew and cast scope.

Settings are read through a fresh `xbmcaddon.Addon()` each time: an `Addon` object
keeps the values it was created with, so the service's own would miss changes.

Tokens are stored only in Kodi's private add-on profile. Portraits are downloaded with
the same bearer token into `userdata/addon_data/script.kodi.xray/portraits`.
