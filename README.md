# Kodi X-Ray

Press one key while a video plays in Kodi to see **who is on screen**. X-Ray pauses the video, recognises the faces in the frame and shows each actor's name, character, portrait and match score, with the director and writers beside them. Select anyone to read their biography and what else they've been in, or browse the whole cast.

It works with your own library, add-on streams and debrid links. On Android, Kodi's default video output hides the picture from add-ons: see [Two ways to get the picture](#two-ways-to-get-the-picture).

![Cards style: four people recognised in a wide shot, with the crew on the right](docs/images/panel-cards.jpg)

| Faces style | X-Ray Info |
|---|---|
| ![A card beside each recognised face](docs/images/panel-faces.jpg) | ![Biography, age and Known For](docs/images/person-info.jpg) |
| **All Cast** | **Second page of the cards** |
| ![The whole cast in billing order](docs/images/all-cast.jpg) | ![Page arrows and the "4 of 4" counter](docs/images/panel-cards-page2.jpg) |

*The Martian (2015), paused in Kodi 22 on LibreELEC 13 with the Estuary skin.*

This is a fork of [**Zewkin/kodi-xray**](https://github.com/Zewkin/kodi-xray). Thanks to its authors for the original add-on, the face-recognition engine and matching logic, and the TMDb and TVmaze metadata providers.

> **Built with AI.** The changes in this fork (code, tests and documentation) were written with [Claude Code](https://claude.com/claude-code) (Anthropic). Parts of the panel design were worked out with OpenAI Codex. The maintainer directed the work and tested every release on real hardware.

## What it does

- **One key.** Press **F4** on a keyboard or the **blue** button on a remote. The video pauses, X-Ray captures the frame and the panel opens. Press the same key again, or Play, to carry on watching. You can choose another key in *Settings → Playback*. While the panel is open, the red, green and yellow buttons are X-Ray's (All Cast, Style, Score); once it closes they do what Kodi normally does with them.
- **Who is on screen.** Each person gets a card with their portrait, name, character and match score. Faces that score just below the threshold still show their closest match, marked *Possible* in amber. Cards run left to right in the order the faces appear on screen. With more than three people, a counter (*1–3 of 4*) and arrows show there's another page.
- **Two styles.** *Cards* puts everyone in a strip at the bottom. *Faces* puts each card beside the face it belongs to and draws a thin frame around the face. The panel moves to the top when it would cover fewer faces there. Switch with **F2** or **Style**.
- **X-Ray Info.** Press OK on a person to see their photo, character, age, biography and the films and series they're known for. Scroll a long biography with Up and Down. From here you can open the person in another add-on, or pick one of their titles.
- **All Cast.** Press **F1** for the whole cast in billing order. For a TV episode, **Episode Cast** lists that episode and **Whole Series** lists everyone in the show by episode count.
- **Crew.** The director and writers appear on the right, in film order. Hide them in *Settings → Panel*.
- **Four colour themes.** Estuary, Violet Dusk, Pine Shadow and Oxblood (*Settings → Panel → Colours*), with adjustable panel opacity.
- **Private by design.** X-Ray captures the frame inside Kodi with `xbmc.RenderCapture`, so it sees only the video, never menus. It identifies titles by their TMDb or IMDb IDs: the stream URL, and any token in it, never leaves the Kodi device. The TMDb key is kept out of every log.
- **Runs on the Kodi device or on a server.** On LibreELEC, CoreELEC, Linux and Windows on x86-64, X-Ray downloads its face engine and runs it on the device, no Docker needed (64-bit ARM such as a Raspberry Pi 4/5 is experimental). Anything else can use a server on your home network.
- **Looks after itself.** X-Ray updates its face engine when nothing is playing, and **Check for Updates** on its start page asks Kodi to fetch a new add-on version straight away. It keeps a small photo cache, clears out old data on its own and never fills the device: with less than 300 MB free it deletes its oldest saved data first and keeps working.

![The four colour themes](docs/images/themes.jpg)

## In a series

Four people in an episode of *Only Murders in the Building*, in both styles: **Faces** puts each card beside its face, **Cards** lines them up with a page counter. In **All Cast**, an episode has two lists: **Episode Cast** for this episode in billing order, and **Whole Series** for everyone in the show, most episodes first.

| Faces | Cards |
|---|---|
| ![Four people, each with a card beside the face](docs/images/series-faces.jpg) | ![The same four in a strip, with the "1–3 of 4" counter](docs/images/series-cards.jpg) |
| **Episode Cast** | **Whole Series** |
| ![The 15 people in this episode, in billing order](docs/images/series-episode-cast.jpg) | ![All 80 people in the show, by episode count](docs/images/series-whole-series.jpg) |

## Install it (about ten minutes)

You need Kodi (tested on Kodi 22) and a free TMDb account.

1. **Allow add-ons from outside Kodi's own list.** Open **Settings → System → Add-ons** and turn on **Unknown sources**. Choose **Yes** at the warning.
2. **Add the X-Ray source.** Go to **Settings → File manager → Add source**. Select `<None>`, enter `https://theged.github.io/kodi-xray/` and choose **OK**. Name it `kodi-xray` and choose **OK**.
3. **Install the repository.** Go to **Settings → Add-ons → Install from zip file → kodi-xray → repository.kodi-xray.zip**. Wait for *Add-on installed*. Kodi now updates X-Ray like any other add-on.
4. **Install Kodi X-Ray.** In the same menu, choose **Install from repository → Kodi X-Ray Repository → Program add-ons → Kodi X-Ray → Install**. If Kodi still says *Could not connect to repository*, restart Kodi and try again.
5. **Get a free TMDb key.** Create an account at [themoviedb.org](https://www.themoviedb.org/signup), open [Settings → API](https://www.themoviedb.org/settings/api) and request a key (choose **Developer**). Copy either the **API Read Access Token** or the shorter **API Key**.
6. **Finish setup.** Open **Add-ons → Program add-ons → Kodi X-Ray** and choose **Finish Setup**. Paste your TMDb key and let X-Ray download the face engine (about 135 MB, checked before use). On a device without a ready-made engine, choose **Settings → Setup → On my home network** and enter your server instead. The start page says **Ready** when you're done.
7. **Try it.** Play a film or episode and press **F4** or the **blue** button.

The first time you use X-Ray on a title, it fetches the cast and a few photos of each actor. The leading actors are ready in seconds and a whole film cast in about a minute; a bar shows the progress, and the panel opens by itself when it's ready.

**Something wrong?** The start page says what's missing. See [`docs/troubleshooting.md`](docs/troubleshooting.md).

![The start page](docs/images/start-page.jpg)

## Where it runs

| Kodi platform | Engine on the Kodi device | Engine on a server |
|---|---|---|
| LibreELEC / CoreELEC, x86-64 | ✅ Tested on LibreELEC 13 (a virtual machine with 2 cores of an Intel i5-7200U): about 0.3 s per 1080p frame, ~375 MB RAM | ✅ |
| Linux desktop, x86-64 | ✅ Same engine as LibreELEC (not separately tested) | ✅ |
| LibreELEC 12+ on Raspberry Pi 4/5, CoreELEC Amlogic-no (64-bit ARM) | 🧪 Experimental: the engine is built and tested on GitHub's ARM machines, but not yet on a real ARM Kodi box | ✅ |
| CoreELEC Amlogic-ng, Raspberry Pi 2/3 (32-bit ARM) | ❌ No engine build | ✅ |
| Windows 10/11, x86-64 | ✅ Downloaded like on LibreELEC | ✅ |
| macOS | ⏳ No engine build yet | ✅ |
| Android TV, Fire TV, Shield, phones and tablets | ❌ Android doesn't let apps run downloaded programs | ✅ Tested on a Sony Android TV (Kodi 22). With *MediaCodec (Surface)* on, Kodi's default, use *Picture source: Video file* or turn Surface off |
| Apple TV / iOS | ❌ | ✅ |
| Samsung Tizen (unofficial Kodi) | ❌ | ❌ The TV plays the video itself, so Kodi can't capture the frame |

### Running the engine on a server

For Android, Apple TV or several Kodi devices, run one engine on a machine that's on when you watch:

- **A Windows PC:** run [**KodiXRayServerSetup.exe**](https://github.com/TheGed/kodi-xray/releases/latest/download/KodiXRayServerSetup.exe). It asks for your TMDb key, starts with Windows and shows the address and token to enter in Kodi; Start, Stop and Check for Updates are in the Start menu. Tested with LibreELEC 13 as the client.
- **Docker** on a NAS, mini PC or Proxmox VM: the image `ghcr.io/theged/kodi-xray` is built for x86-64 and 64-bit ARM (`linux/amd64`, `linux/arm64`) with every engine release, so Watchtower, Komodo or Portainer can keep it current.

See [`docs/install.md`](docs/install.md) for every option.

Recognition can't run in Kodi's own Python: it has no NumPy or OpenCV, and the same networks in plain Python would take minutes per face.

## Two ways to get the picture

*Settings → Advanced → Picture source* decides how the face engine gets the paused frame:

| | Screen (default) | Video file |
|---|---|---|
| How it works | Kodi captures the paused picture: only the video, never menus | The face engine reads the paused frame from the video file, which the add-on hands it at a private address while the video plays |
| Your library and network files (SMB, NFS, WebDAV, HTTP, FTP, local disks) | ✅ | ✅ |
| Add-on streams (POV, debrid links) | ✅ | ❌ Not yet: reading a stream through Kodi takes longer than X-Ray waits |
| Live TV, disc images (ISO) | ✅ | ❌ |
| Android with *MediaCodec (Surface)* on, Kodi's default there | ❌ The picture goes straight to the display hardware, so Kodi can't capture it: turn Surface off, or use Video file | ✅ |
| Time per X-Ray, engine on the Kodi device (LibreELEC, 2 cores of an Intel i5-7200U) | about 0.3 s | 1–5 s for 1080p, 8–9 s for 4K HEVC |
| Time per X-Ray, engine on a server (Debian virtual machine, 2 cores of the same i5-7200U) | 1.3–3 s | 0.8–12 s, depending on the file and where it is stored |
| What the engine gets | the paused picture | the part of the file around the paused point; passwords and stream links stay in Kodi |

*Where faces are checked* is a separate choice (*Settings → Setup*): **On this device** runs the face engine on the Kodi device itself, **On my home network** sends the work to a server.

## How well it recognises people

- **Recent films and series:** correct matches usually score 50–80%.
- **Older films:** less reliable. TMDb photos mostly show actors as they look today, so a face from a 1970s film may reach only 20–35% and show as *Possible*.
- **Small faces:** X-Ray finds faces from about 28 pixels, and anything under 42 pixels shows only as *Possible*.
- **One frame:** every match comes from the single paused frame.
- **Series:** X-Ray also fetches the rest of the show's cast in the background, so it can spot people in recaps and flashbacks. It shows them only as confident matches.

The score is the similarity between the face on screen and the actor's reference photos, not a probability.

## Settings worth knowing

- **When I select a person** (*Playback*): what OK opens from a card. **Auto** opens POV, Fen, Umbrella or TMDb Helper if you started the video there, and your Kodi library otherwise. You can also pick one of those, or **Nothing**.
- **Show X-Ray Info first** (*Playback*): **Always** opens X-Ray Info before anything else, **Local videos only** does that just for your own files, and **Off** goes straight to the person page above.
- **Panel style, Colours, Panel opacity, Match score, Shortcut keys** (*Panel*): how the panel looks. Shortcut keys can show as *F1:* labels or coloured edges for remotes.
- **Picture source** (*Advanced*): **Screen** or **Video file**, compared in [Two ways to get the picture](#two-ways-to-get-the-picture). Video file reads from any source Kodi plays from, with the passwords already saved in Kodi: they never leave it. Use it where Kodi can't capture the picture, such as Android with MediaCodec (Surface) on. Needs face engine 13 or later, or an updated server.
- **Storage** on the start page: how much the engine and saved data use and how much space is free, with **Clear saved data** and **Remove face engine**. Saved photos and results are a cache: with under 300 MB free the oldest go first, and X-Ray keeps working.

## What this fork has built

The original add-on (0.1.0) had the server read the same video file over NFS, set up in a Proxmox LXC container. Building on its engine and matching logic, this fork has grown into an add-on anyone can install from a Kodi repository:

- **Works with streams as well as your own files.** Kodi captures the paused picture itself, so streams, debrid links and add-on videos work as well as your own files, and nothing about the stream leaves Kodi. For your own files there is also *Picture source: Video file*, tested over SMB, NFS, WebDAV, HTTP and FTP, up to 4K Dolby Vision; it also works on Android where Kodi can't capture the picture.
- **No server needed.** On LibreELEC, CoreELEC, Linux and Windows (x86-64) the face engine runs on the Kodi device itself, downloaded and checked by the add-on: about 0.3 s per 1080p frame on 2 cores of a 2016 laptop CPU (Intel i5-7200U). 64-bit ARM is experimental.
- **A server when you want one.** A one-click Windows installer with Start, Stop and Check for Updates in the Start menu, and a Docker image for x86-64 and 64-bit ARM.
- **A complete panel.** Two styles, four colour themes, X-Ray Info with biography and Known For, All Cast with episode and series casts, crew, page arrows, mouse support, and person pages in POV, Fen, Umbrella, TMDb Helper or your library.
- **Keeps itself current and tidy.** Add-on updates through the X-Ray repository, engine updates when nothing plays, and saved data that behaves as a cache, so the device never fills up.
- **Tested.** More than 470 automated tests (add-on and engine), 13 engine releases built and smoke-tested on GitHub for Linux, Windows and ARM, and every release checked by hand on LibreELEC (and on a Windows PC since Windows support arrived).

## Status

This is version 1.0. Every release was tested on LibreELEC 13 (Kodi 22, Estuary, x86-64, a virtual machine with 2 cores of an Intel i5-7200U), with the engine both on the device and on a Debian 12 server: both panel styles, all four themes, page arrows, X-Ray Info, All Cast with episode and series casts, person pages in POV, TMDb Helper and the Kodi library, engine and add-on updates, and storage clean-up.

*Picture source: Video file* was tested from Kodi 22 on Windows, on LibreELEC and on a Sony Android TV against SMB, NFS, WebDAV, HTTP and FTP sources on a Debian server, including 4K Dolby Vision files, with the engine on the device and on the server. Times are in [Two ways to get the picture](#two-ways-to-get-the-picture).

On the Sony Android TV (Kodi 22, MediaCodec (Surface) on by default) Screen can't capture the picture, and X-Ray says so; Video file works there, and so does Screen with Surface turned off. The TV's remote colour buttons were tested too.

Not tested yet: a CEC or IR remote's colour buttons (only an Android TV remote and a keyboard), Fen and Umbrella person pages, skins other than Estuary (the panel uses Estuary's font names), and any ARM device (the 64-bit ARM engine is experimental: reports are welcome).

Issues and pull requests are welcome. What changed in each release: [`CHANGELOG.md`](CHANGELOG.md).

## Credits and licence

- Original project: [Zewkin/kodi-xray](https://github.com/Zewkin/kodi-xray), MIT licence.
- This fork: MIT licence, see [`LICENSE`](LICENSE).
- Face models: YuNet and SFace from [OpenCV Zoo](https://github.com/opencv/opencv_zoo).
- Metadata and images: [TMDB](https://www.themoviedb.org/) and [TVmaze](https://www.tvmaze.com/). This product uses the TMDB API but is not endorsed or certified by TMDB.

The upstream README, which covers the original NFS/file mode and Proxmox LXC deployment, is in [`docs/upstream-readme.md`](docs/upstream-readme.md).
