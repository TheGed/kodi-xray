# Kodi X-Ray: screen-mode fork

Press one key while watching anything in Kodi and see **who is on screen**:
actor, character, a small portrait and a match score, plus the director and
writers. Pick anyone to see what else they are in, or browse the whole cast.

This is a fork of [**Zewkin/kodi-xray**](https://github.com/Zewkin/kodi-xray).
Many thanks to its authors: the face-recognition backend, the matching logic,
the TMDb/TVmaze metadata providers and the original add-on all come from that
project. This fork adds a way to use it with **any** video source.

> **Built with AI.** The changes in this fork (code, tests and
> documentation) were written with [Claude Code](https://claude.com/claude-code)
> (Anthropic). The bottom-panel layout, the All cast view and the
> similarity-score display were designed with OpenAI Codex. Everything was
> directed and tested by the maintainer on real hardware.

![Cards style: who is on screen, with the crew on the right](docs/images/panel-bottom.jpg)

| Faces style | All cast | Colours: Oxblood |
|---|---|---|
| ![A card beside each recognised face](docs/images/panel-faces.jpg) | ![The whole cast in billing order](docs/images/all-cast.jpg) | ![The Oxblood palette](docs/images/colours-oxblood.jpg) |

*Screenshots from a LibreELEC 13 box (Kodi 22, Estuary), with the film paused.*

## What this fork adds

- **Screen mode.** Upstream reads the media file on the server through an NFS
  path. This fork captures the paused video frame inside Kodi instead
  (`xbmc.RenderCapture`, about 20 ms, video only, no on-screen menus). Library
  files, add-on streams and debrid links all work. The stream URL and any
  token in it never leave the Kodi device; titles are identified by their
  TMDb/IMDb IDs.
- **One key.** F5 by default; any key or remote colour button can be
  assigned from the add-on settings. It pauses at once, captures, and shows
  the panel. Press it again (or Play) to continue watching.
- **Cards panel.** "On screen" cards (portrait, actor in large type,
  character underneath, similarity score), "Crew" cards (Director, Writer, or
  "Director & Writer" on one card), and an **All Cast** view in billing order
  that scrolls a row at a time. For an episode it is the **Episode Cast**
  when TMDb has that episode's credits, with a **Whole Series** tab listing
  everyone in the show by episode count. Navigate with the arrow keys and press OK on a person to
  open their page (see *Person pages* below).
- **Possible matches.** When a face scores below the match threshold, the
  closest cast member is still shown, labelled *Possible*, with a dimmed
  portrait and a warning-coloured score.
- **Dolby Vision.** Frames captured before DV processing are detected and
  converted from their luma channel.
- **Internal or external engine.** The add-on can start the recognition
  engine on the Kodi device itself (no Docker, listens on 127.0.0.1 only), or
  use a server on your network.
- **Housekeeping.** Small portraits, a configurable portrait cache on the
  Kodi device (100 by default), and daily pruning on the engine side.

## The panel

- **Two styles.** *Cards*: a strip with cast and crew cards. *Faces*: a card
  beside each recognised face, with a thin frame around the face; the crew
  sits in a dock. Both sit at the bottom of the screen and move to the top
  when that hides clearly less of the faces (a recognised face counts most,
  a *Possible* one less, an unmatched one least; on a tie they stay down); at the top they leave room for Kodi's own
  paused bar, and the Cards buttons move below the cards. Switch with the **Style** button
  on the panel or the Menu key (**C** on a keyboard); the default is set in
  *Settings → Panel → Panel style*.
- **Cast photos still coming.** Pressed X-Ray before the cast photos of a new
  title were in? A slim *Getting cast photos* bar shows the progress and the
  panel opens by itself when they are ready (OK shows what there is now).
- **Shortcuts.** While the panel is open, F1/F2/F3 (red/green/yellow on a
  remote) work the buttons next to X-RAY, and switch Episode Cast / Whole
  Series in the cast list. They do nothing while the panel is closed.
  *Settings → Panel → Shortcut keys* shows them on the buttons as *F1:*
  labels or as red, green and yellow edges. The key hints read
  *Back: Close* next to X-RAY and *OK: Open in POV · F5: Play* on the right.
- **Storage.** *Settings → Clear saved data* deletes the cast photos and
  recognition data on the device (they are fetched again when needed);
  *Remove face engine* deletes the engine itself. The add-on's start page
  shows both sizes under *Storage*.
- **Progress messages.** Small notices like *Analysing faces…* can be turned
  off in *Settings → Panel → Progress messages*; warnings always show.
- **Match score.** The **Score** button on the panel turns it on or off. How
  it is written, *Percent* or *Statistics* (similarity and the gap to the next
  actor), is chosen in *Settings → Panel → Match score*.
- **Possible.** An uncertain match: the closest cast member, shown in amber.
- **Panel opacity.** 50–100 %, default 90 %. At 100 % nothing behind the
  panel (such as subtitles) shows through.
- **Colours.** *Estuary* (default, matches Kodi's own skin), *Oxblood*,
  *Violet Dusk* and *Pine Shadow*: *Settings → Panel → Colours*.
- **Cards.** Every card type has one fixed portrait size, with the text
  centred beside it; long names wrap instead of being cut, and a middle name
  gets a third line before the type gets smaller.
  Crew cards carry their job (Director, Writer, Director & Writer) on a band
  across the top, so they never look like cast cards. The crew sits on the
  right in film order, the same in both styles, and can be hidden with
  *Settings → Panel → Director and writers*.

### Person pages

Press OK on a person to open their page. *Settings → Playback → When I select
a person*:

- **Auto** (default): the add-on you were watching from. Browse POV,
  Fen, Umbrella or TMDb Helper, play something, and OK opens the person in
  that add-on. For your own videos it uses the second setting,
  *Person page for local videos* (Kodi library by default).
- **Kodi library**: your films and shows with that person.
- **POV**, **Fen**: the person's page. **Umbrella**, **TMDb Helper**: their
  films and shows. People from your library's cast (no TMDb id) are looked up
  by name.
- **Nothing**.

Back returns to the paused video.

## Where it runs

| Kodi platform | On this device (engine inside Kodi's device) | On my home network (engine on a server) |
|---|---|---|
| LibreELEC / CoreELEC, x86-64 | ✅ Tested on LibreELEC 13 (Intel i5-7200U): ready in 2 s, ~0.3 s per 1080p frame, ~375 MB RAM | ✅ |
| LibreELEC / CoreELEC, ARM (Raspberry Pi, Amlogic boxes) | ⏳ Needs an ARM build of the engine (not published yet) | ✅ |
| Linux desktop, x86-64 | ✅ Same engine as LibreELEC (not separately tested) | ✅ |
| Windows | ⏳ Needs a Windows build of the engine (not published yet) | ✅ |
| macOS | ⏳ Needs a macOS build of the engine (not published yet) | ✅ |
| Android TV, Fire TV, Shield, Android phones/tablets (Kodi APK) | ❌ Android does not allow apps to run downloaded programs | ✅ |
| Apple TV / iOS | ❌ | ✅ |

The external server runs with Docker Compose, plain Python + systemd, or on
Windows; see [`docs/install.md`](docs/install.md). Tested: Debian 12 with
Docker.

Pure-Python recognition inside Kodi is not practical: Kodi's Python has no
NumPy or OpenCV, and the same neural networks in plain Python would take tens
of seconds to minutes per face.

## How well it recognises people

- Recent films and series: works well. Correct matches typically score
  50–80 %.
- Old films: weaker. Reference photos come from TMDb profiles, which mostly
  show the actors today, so a 1974 face scores around 20–35 % and appears as
  *Possible* at best.
- Small or distant faces are detected from about 28 px, but anything under
  42 px is only ever shown as *Possible*.
- Each recognition uses a single paused frame.
- Series: the rest of the show's cast (TMDb) is fetched in the background
  after the episode's own, so a face from a recap or flashback is still
  known. Those people are shown only as a sure match and are not listed in
  All cast.

The score is the cosine similarity between the face and the actor's
reference photos. It is not a probability.

## Setup in short

1. Add the repository (once). Updates then install automatically, like any
   other Kodi repository:
   - *Settings > System > Add-ons*: turn on **Unknown sources** (Kodi asks
     this for every add-on installed from a zip).
   - *Settings > File manager > Add source*, enter
     `https://theged.github.io/kodi-xray/` and name it `kodi-xray`.
   - *Settings > Add-ons > Install from zip file > kodi-xray >
     repository.kodi-xray.zip*.
   - *Install from repository > Kodi X-Ray Repository > Program add-ons >
     Kodi X-Ray*.
2. Open the add-on. Its start page shows **Finish setup** until everything is
   ready:
   - your own free **TMDb API key** from
     [themoviedb.org](https://www.themoviedb.org/settings/api), either the short
     API Key or the long API Read Access Token;
   - the face engine download (about 135 MB, checked with SHA-256) when faces
     are checked **on this device**. On Android choose **On my home network**
     in *Settings → Setup* and enter your server's address and token.
3. The X-Ray button is **F5**; change it on the start page or in
   *Settings → Playback*.
4. Play something and press the X-Ray button.

The first time you open a title, the engine fetches the cast and five
reference photos per actor. The leading actors are ready after a few seconds;
a full film cast takes about a minute.

Full instructions: [`docs/install.md`](docs/install.md). Running the engine
on a server in Docker: [step by step](docs/install.md#option-a-docker-compose-linux-server-nas-proxmox-vm).

## Status

Early and in active development. Not yet published:

- engine builds for ARM, Windows and macOS.

### What was tested (0.9.7)

On one LibreELEC 13 box (Kodi 22, Estuary skin, x86-64, display at 23.98 Hz),
engine on the device (engine-v8 build) and on a Debian 12 server:

- 0.9.7: Episode Cast / Whole Series (Silo: 42 in the episode, 91 in the
  series, most episodes first), F1-F3 and the colour buttons, Score in the
  Faces style, the style switch drawing the new panel before removing the
  old one, *Clear saved data*. The final look of the shortcut labels was
  checked in renders only, not yet on the TV;

- both panel styles, the top dock, Score on/off, All cast scrolling, the
  four colour palettes, every setting in the add-on;
- the loading panel on a new title (progress, opening by itself, OK: Show
  Now, Back), on the device and on the server;
- series: the rest of a show's cast fetched in the background and kept out
  of All cast (Silo, on the server);
- key response with the panel up at 23.98 Hz (measured);
- person pages in POV, TMDb Helper and your library, from cast and crew
  cards; *Auto* picking POV or TMDb Helper after browsing them;
- the messages for a missing add-on (Fen, Umbrella), a rejected token and
  an unreachable server;
- the engine download and its update to the v7 build, and the switch between
  the device and a server (the v8 build was installed by hand; its download
  through the add-on was not run again).

Not tested yet:

- *Remove face engine* on the device (tested in the unit tests only);
- Fen and Umbrella pages (not installed on the test box);
- a recap face actually recognised from the series cast (the photos are
  fetched; no recap scene was at hand);
- skins other than Estuary: the panel uses Estuary's font names, so other
  skins may show different sizes;
- Linux desktops, other x86-64 hardware, and any ARM device.

Issues and pull requests are welcome.

## Credits and licence

- Original project: [Zewkin/kodi-xray](https://github.com/Zewkin/kodi-xray), MIT licence.
- This fork: written with Claude Code (Anthropic); panel and score design
  with OpenAI Codex. MIT licence, see [`LICENSE`](LICENSE).
- Face models: [OpenCV Zoo](https://github.com/opencv/opencv_zoo) YuNet and SFace.
- Metadata and images: [TMDB](https://www.themoviedb.org/) and
  [TVmaze](https://www.tvmaze.com/). This product uses the TMDB API but is not
  endorsed or certified by TMDB.

The upstream README with the original NFS/file mode and the Proxmox LXC
deployment is kept in [`docs/upstream-readme.md`](docs/upstream-readme.md).
