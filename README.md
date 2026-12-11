# Kodi X-Ray: screen-mode fork

Press one key while watching a video in Kodi to see **who is on screen**. X-Ray shows each match with the actor’s name, character, a small portrait and a match score. It also lists the director and writers. Select a person to see what else they’ve worked on, or browse the whole cast.

This is a fork of [**Zewkin/kodi-xray**](https://github.com/Zewkin/kodi-xray). Thanks to its authors for the original add-on, the face-recognition engine and matching logic, and the TMDb and TVmaze metadata providers. This fork adds screen mode so X-Ray can work with any video source Kodi can play.

> **Built with AI.** The changes in this fork (code, tests and documentation) were written with [Claude Code](https://claude.com/claude-code) (Anthropic). The bottom-panel layout, the All Cast view and the match score display were designed with OpenAI Codex. The maintainer directed the work and tested it on real hardware.

![Cards style: who is on screen, with the crew on the right](docs/images/panel-bottom.jpg)

| Faces style | All Cast |
|---|---|
| ![A card beside each recognised face](docs/images/panel-faces.jpg) | ![The whole cast in billing order](docs/images/all-cast.jpg) |

The four colour themes (*Settings → Panel → Colours*):

| Estuary (default) | Violet Dusk |
|---|---|
| ![Estuary](docs/images/theme-estuary.jpg) | ![Violet Dusk](docs/images/theme-violet.jpg) |
| **Pine Shadow** | **Oxblood** |
| ![Pine Shadow](docs/images/theme-pine.jpg) | ![Oxblood](docs/images/theme-oxblood.jpg) |

*Screenshots of The Martian (2015), paused on a LibreELEC 13 box running Kodi 22 with the Estuary skin.*

## What this fork adds

- **Screen mode.** The original add-on reads the media file on the server through an NFS path. This fork captures the paused frame inside Kodi instead, using `xbmc.RenderCapture`. Capture takes about 20 ms and includes only the video, not on-screen menus. It works with library files, add-on streams and debrid links. X-Ray identifies titles by their TMDb or IMDb IDs. The stream URL, including any token in it, never leaves the Kodi device.
- **One key.** By default, press **F4** on a keyboard or the **blue** button on a remote. The video pauses at once, then X-Ray captures the frame and opens the panel. Press the same key again (or press Play) to resume. You can assign a different key in the add-on settings.
- **Cast and crew cards.** **On screen** cards show a portrait, the actor’s name in large type, the character underneath and a match score. **Crew** cards are labelled **Director**, **Writer** or **Director & Writer** if the same person did both jobs. **All Cast** lists the cast in billing order and scrolls one row at a time. For an episode with credits on TMDb, it opens on the **Episode Cast** tab, and the **Whole Series** tab lists everyone in the show by episode count. Use the arrow keys to move between cards and press OK to open a person’s page (see *Person pages* below).
- **Possible matches.** If a face scores below the match threshold, X-Ray still shows the closest cast member, labelled *Possible*, with a dimmed portrait and an amber score.
- **Dolby Vision.** X-Ray detects frames captured before Dolby Vision processing and converts them using their luma channel.
- **Engine on the device or on a server.** X-Ray can start the recognition engine on the Kodi device itself, without Docker. The engine listens only on `127.0.0.1`. You can also run it on a server on your network.
- **Storage management.** X-Ray uses small portraits and keeps a configurable cache on the Kodi device (100 portraits by default). The engine clears out old data daily.

## The panel

- **Two styles.** *Cards* shows cast and crew in a strip. *Faces* puts a card beside each recognised face, draws a thin frame around the face and puts the crew in a dock. Both styles default to the bottom of the screen. The panel moves to the top if it would cover clearly less of the faces there. Recognised faces count most, *Possible* matches count less and unmatched faces count least. On a tie, the panel stays at the bottom. At the top, it leaves room for Kodi’s pause bar, and the buttons in *Cards* move below the cards. Switch styles with **Style** or the Menu key (**C** on a keyboard). Set the default in *Settings → Panel → Panel style*.
- **Loading cast photos.** If you press X-Ray before the cast photos are ready, a slim *Getting cast photos* bar shows the progress. The panel opens automatically when the photos are ready. Press OK to see the results available so far.
- **Shortcuts: the four colour buttons.** With the panel open, F1–F4 (or red, green, yellow and blue on a remote) work the four buttons beside X-RAY: **All Cast**, **Style**, **Score** and **Play**. **Play** is the X-Ray key itself: it closes the panel and the video goes on. If you’ve assigned a different X-Ray key, the **Play** button shows that key instead (the default before 0.9.8 was F5). In the cast list, F1 selects **Episode Cast** and F2 selects **Whole Series**. F1–F3 do nothing when the panel is closed. Choose *F1:* labels or coloured edges in *Settings → Panel → Shortcut keys*. The panel shows **Back: Close** beside X-RAY and what OK does on the right, such as **OK: Open in POV**.
- **Automatic engine updates.** When the engine runs on the Kodi device, X-Ray checks for a newer engine once a day and after the add-on updates. It downloads the update only when nothing is playing, and the new engine starts the next time nothing is playing. To turn this off, go to *Settings → Update face engine automatically*. A Docker server can follow new releases too (see *Running the engine on a server*).
- **Storage.** *Settings → Clear saved data* deletes cast photos and recognition data from the device. X-Ray fetches them again when needed. *Remove face engine* deletes the engine itself. The start page shows how much space each uses under *Storage*.
- **Progress messages.** To hide notices such as *Analysing faces…*, go to *Settings → Panel → Progress messages*. Warnings always appear.
- **Match score.** Use **Score** to show or hide scores. In *Settings → Panel → Match score*, choose *Percent* or *Statistics*. *Statistics* shows the similarity and the gap to the next closest match.
- **Panel opacity.** Adjustable from 50% to 100%, with a default of 90%. At 100%, nothing behind the panel, including subtitles, shows through.
- **Cards.** Each type of card uses a fixed portrait size, with text centred beside the portrait. Long names wrap instead of being cut off. If there’s a middle name, the card uses a third line before shrinking the text. Crew cards have a band across the top with the person’s job, so they’re easy to tell apart from cast cards. In both styles, the crew appears on the right in film order. To hide the crew, go to *Settings → Panel → Director and writers*.

### Person pages

Select a person and press OK to open their page. Choose what opens in *Settings → Playback → When I select a person*:

- **Auto** (default): if you browsed POV, Fen, Umbrella or TMDb Helper and started playback there, OK opens the person in that add-on. For your own videos, X-Ray uses *Person page for local videos*, which defaults to Kodi library.
- **Kodi library**: shows films and series in your library that feature the person.
- **POV** or **Fen**: opens the person’s page.
- **Umbrella** or **TMDb Helper**: opens the person’s films and series.
- **Nothing**: doesn’t open a page.

X-Ray looks up people from your library cast by name if they have no TMDb ID. Press Back to return to the paused video.

## Where it runs

| Kodi platform | On this device (engine on the Kodi device) | On my home network (engine on a server) |
|---|---|---|
| LibreELEC / CoreELEC, x86-64 | ✅ Tested on LibreELEC 13 (Intel i5-7200U): ready in 2 s, ~0.3 s per 1080p frame, ~375 MB RAM | ✅ |
| LibreELEC / CoreELEC, ARM (Raspberry Pi, Amlogic boxes) | ⏳ Needs an ARM build of the engine (not published yet) | ✅ |
| Linux desktop, x86-64 | ✅ Same engine as LibreELEC (not separately tested) | ✅ |
| Windows | ⏳ Needs a Windows build of the engine (not published yet) | ✅ |
| macOS | ⏳ Needs a macOS build of the engine (not published yet) | ✅ |
| Android TV, Fire TV, Shield, Android phones/tablets (Kodi APK) | ❌ Not supported: Android restricts apps from running downloaded executables | ✅ |
| Apple TV / iOS | ❌ | ✅ |

You can run the server with Docker Compose, plain Python and systemd, or on Windows. See [`docs/install.md`](docs/install.md). The server was tested on Debian 12 with Docker.

Pure-Python recognition inside Kodi isn’t practical. Kodi’s Python environment doesn’t include NumPy or OpenCV, and running the same neural networks in plain Python would take tens of seconds to minutes per face.

## How well it recognises people

- **Recent films and series:** Recognition works well. Correct matches typically score 50–80%.
- **Older films:** Recognition is less reliable. TMDb profile photos mostly show actors as they look today. A face from a 1974 film may score around 20–35% and appear as *Possible* at best.
- **Small or distant faces:** X-Ray can detect faces from about 28 px. It only ever shows faces under 42 px as *Possible*.
- **Single-frame recognition:** Each match is based on one paused frame.
- **Series:** After fetching the episode’s cast from TMDb, X-Ray fetches the rest of the show’s cast in the background so it can recognise people from recaps or flashbacks. It shows these people on screen only when they’re confident matches, never as *Possible*. They are listed in the **Whole Series** tab, not in **Episode Cast**.

The score measures cosine similarity between the face on screen and the actor’s reference photos. It isn’t a probability.

## How to install it (step by step)

You need Kodi (tested on Kodi 22) and a free TMDb account. Allow about ten minutes.

1. **Allow add-ons from outside Kodi’s own list.** On the Kodi home screen, select the cog to open **Settings**. Go to **System → Add-ons** and turn on **Unknown sources**. Kodi shows a warning. Choose **Yes**. You only need to do this once.
2. **Open the source form.** Go back to the main **Settings** screen. Select **File manager → Add source**. A box opens with a path field showing `<None>` and a name field below it.
3. **Add the X-Ray source.** Select `<None>`, enter `https://theged.github.io/kodi-xray/` exactly as shown and choose **OK** to confirm the address. In the name field below it, enter `kodi-xray`. Choose **OK** to save the source. You should now see `kodi-xray` in **File manager**.
4. **Install the repository.** Go back to the main **Settings** screen and select **Add-ons → Install from zip file**. Select `kodi-xray`, then `repository.kodi-xray.zip`. Wait for the **Add-on installed** message in the corner. From now on, Kodi updates X-Ray through this repository like any other add-on.
5. **Install Kodi X-Ray.** In the same **Add-ons** menu, select **Install from repository → Kodi X-Ray Repository → Program add-ons → Kodi X-Ray → Install**.
6. **Get your free TMDb key.** Create an account at [themoviedb.org](https://www.themoviedb.org/signup). Open [Settings → API](https://www.themoviedb.org/settings/api) and request a key. Choose **Developer** for personal use. Copy either the long **API Read Access Token** or the short **API Key**. X-Ray accepts either and uses it to fetch cast lists and photos.
7. **Finish setup.** From the Kodi home screen, go to **Add-ons → Program add-ons → Kodi X-Ray**. The start page shows **Finish setup** until setup is complete. Paste your TMDb key and let X-Ray download the face engine (about 135 MB). X-Ray checks the download for damage before using it. On Android, Apple TV or any other device without a ready-made engine, choose **Settings → Setup → On my home network** instead and enter your server details (see below). Setup is complete when the start page says **Ready**.
8. **Try it.** Play a film or episode and press **F4** on a keyboard or the **blue** button on a remote. The video pauses and X-Ray shows who’s on screen. Use the arrows to select a person and press OK to open their page. Press **F4** or **blue** again to resume. To choose a different key, select **X-Ray button: F4** on the add-on’s start page.

The first time you use X-Ray on a title, the engine fetches the cast list and five photos per actor. The leading actors are usually ready in a few seconds, and a full film cast takes about a minute. The loading bar shows progress until the panel opens.

**Something wrong?** The start page tells you what’s missing. See [`docs/troubleshooting.md`](docs/troubleshooting.md) for common problems.

### Running the engine on a server

For Android, Apple TV or a setup with several Kodi devices, run one copy of the engine in Docker on an always-on machine at home, such as a NAS, a mini PC or a Proxmox VM.

The ready-made image is `ghcr.io/theged/kodi-xray`. It’s rebuilt for every engine release. You can automate updates with Watchtower, Komodo or Portainer, or fetch the latest image yourself with `docker compose pull`.

[Step by step](docs/install.md#option-a-docker-compose-linux-server-nas-proxmox-vm). For all server options, see [`docs/install.md`](docs/install.md).

## Status

X-Ray is in early, active development. Engine builds for ARM, Windows and macOS haven’t been published yet.

### What was tested (0.9.10)

Testing used one LibreELEC 13 box (Kodi 22, Estuary skin, x86-64, display at 23.98 Hz). The engine ran both on the device (engine-v8) and on a Debian 12 server.

- **0.9.10:** with four crew members (the most shown at once) the header no longer runs into the Crew dock or off the screen: *Back: Close* joins the hint line, then the buttons get less padding (Cards) or a row of their own (Faces). Unit tests with Kodi's font widths and renders; not yet seen on the TV.
- **0.9.9 / engine-v9:** F4 on the panel confirmed on the TV; pressing F4 on the panel only resumes (it used to resume and capture again); cast photos for the title on screen come first, its own cast before the rest of a series; people checked for another title in the past week are not asked again. Unit tests and a copy of the test box's database; the release itself is installed by the automatic updates.
- **0.9.8:** F4 as the X-Ray key and **Play** on the panel, in both styles and all four colour themes (shown above). Automatic engine updates were covered by unit tests; a live update needs the next engine release.
- **0.9.7:** **Episode Cast** and **Whole Series** in *Silo* (42 people in the episode and 91 in the series, with the most episodes first in **Whole Series**); F1–F3 and the colour-button shortcuts; **Score** in *Faces*; and switching styles by drawing the new panel before removing the old one. Testing also covered **Clear saved data**, **Remove face engine** and downloading the engine again (engine-v8 from GitHub, about 20 s).
- Both panel styles, the top dock, showing and hiding scores, **All Cast** scrolling and every add-on setting.
- Loading a new title with the engine on the device and on the server: progress, automatic opening, **OK: Show Now** and Back.
- Fetching the rest of a show’s cast in the background (*Silo*, on the server).
- Key response with the panel open, measured at 23.98 Hz.
- Opening person pages in POV, TMDb Helper and the Kodi library from cast and crew cards. **Auto** selected POV or TMDb Helper after browsing the respective add-on.
- Messages for missing add-ons (Fen and Umbrella), a rejected token and an unreachable server.
- Switching between the engine on the device and the engine on a server.

Not tested yet:

- The blue button on a real remote. It has its own mapping; only F4 on a keyboard was pressed.
- Fen and Umbrella person pages. Neither add-on was installed on the test box.
- Recognition of a face from the wider series cast in a recap. The photos were fetched, but no recap scene was available.
- Skins other than Estuary. The panel uses Estuary’s font names, so other skins may display text at different sizes.
- Linux desktops, other x86-64 hardware and any ARM device.

Issues and pull requests are welcome.

## Credits and licence

- Original project: [Zewkin/kodi-xray](https://github.com/Zewkin/kodi-xray), MIT licence.
- This fork: written with Claude Code (Anthropic); panel and score design with OpenAI Codex. MIT licence, see [`LICENSE`](LICENSE).
- Face models: YuNet and SFace from [OpenCV Zoo](https://github.com/opencv/opencv_zoo).
- Metadata and images: [TMDB](https://www.themoviedb.org/) and [TVmaze](https://www.tvmaze.com/). This product uses the TMDB API but is not endorsed or certified by TMDB.

The upstream README, which covers the original NFS/file mode and Proxmox LXC deployment, is kept in [`docs/upstream-readme.md`](docs/upstream-readme.md).
