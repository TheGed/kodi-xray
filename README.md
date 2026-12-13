# Kodi X-Ray

Press **F4** on a keyboard or the **blue button** on a remote while a film or episode is playing in Kodi. X-Ray pauses the video and opens a panel immediately. It checks the paused frame against the cast and shows who’s on screen, which characters they play, and who directed and wrote the title.

[Install Kodi X-Ray](#install) to get started.

![Kodi X-Ray showing actor cards and crew in The Martian](docs/images/panel-cards.jpg)

| Faces | X-Ray Info |
|---|---|
| ![Actor cards beside their faces](docs/images/panel-faces.jpg) | ![A person's biography, age and Known For titles](docs/images/person-info.jpg) |
| **All Cast** | **Crew Info** |
| ![The film's cast in billing order](docs/images/all-cast.jpg) | ![The director's page: biography and Known For titles](docs/images/crew-info.jpg) |

*The Martian (2015) in Kodi 22 on LibreELEC 13 with the Estuary skin.*

This is a fork of [**Zewkin/kodi-xray**](https://github.com/Zewkin/kodi-xray), built with [Claude Code](https://claude.com/claude-code); see [Credits](#credits).

## Features

- **See who’s in the shot.** Actor cards show names, characters, photos and match scores. An amber **Possible** label marks a less certain match. The score measures similarity to reference photos.
- **Choose how cards appear.** **Cards** puts actors in a row. **Faces** puts each card beside its own face, joined by a thin line. The panel also shows directors and writers.
- **Look beyond the shot.** **All Cast** lists the cast in billing order. For a TV episode, you can switch between **Episode Cast** and **Whole Series** when both lists are available. **X-Ray Info** shows a person’s biography, age and Known For titles.
- **Use your library or streams.** X-Ray works with library videos and add-on streams, also on Android with hardware decoding on. [Pick your setup](#2-pick-your-setup)

## Requirements

- **Kodi**, tested on Kodi 22 with the Estuary skin.
- A free [TMDb account](https://www.themoviedb.org/signup) and an **API Key** or **API Read Access Token**. Request one as a **Developer** under [Settings → API](https://www.themoviedb.org/settings/api).
- A **face engine** on your Kodi device or an awake computer on your home network. On-device setup needs about **400 MB of free RAM** and **750 MB of free disk space during installation**. The download is about **135 MB**. [Installation guide](docs/install.md)

## Install

### 1. Add the Kodi repository and install X-Ray

1. In Kodi, go to **Settings → System → Add-ons**, turn on **Unknown sources**, and accept the prompt.
2. Go to **Settings → File manager → Add source**. Select `<None>`, enter `https://theged.github.io/kodi-xray/`, and name the source `kodi-xray`.
3. Go to **Settings → Add-ons → Install from zip file → kodi-xray** and select `repository.kodi-xray.zip`.
4. Choose **Install from repository → Kodi X-Ray Repository → Program add-ons → Kodi X-Ray → Install**.

### 2. Pick your setup

X-Ray needs a **face engine**. It runs on the Kodi device itself or on a home server that several Kodi devices can share (**Settings → Setup → Where faces are checked**). Separately, you choose how the engine gets the paused picture (**Settings → Playback → Picture source**):

- **Screen**: Kodi captures the picture on screen. Fast, and the default.
- **Video file**: the engine reads the paused frame from the video itself, through a private link that Kodi provides. It works with your own files (local, SMB, NFS, WebDAV, HTTP, FTP) and with add-on streams that play a video file from a web link. It doesn't work with Live TV, disc images or adaptive (HLS/DASH) streams: use **Screen** for those.

| Your Kodi device | Where the engine runs | Screen | Video file |
|---|---|---|---|
| LibreELEC, CoreELEC, Linux or Windows 10/11 on x86-64 | On this device, or a home server | **Recommended** · 2–3 s | Works · about 5–8 s for a 4K frame |
| Android, Android TV, Fire TV, Shield with **MediaCodec (Surface)** on (Kodi's default) | Home server | Not possible | **Recommended** · about 5–7 s for a 4K frame² |
| Android, Android TV, Fire TV, Shield with **MediaCodec (Surface)** off | Home server | Works² | Works² |
| Raspberry Pi 4/5 (LibreELEC 12+), CoreELEC Amlogic-no (64-bit ARM) | Home server, or on this device (experimental) | Untested | Untested |
| macOS, Apple TV/iOS, 32-bit ARM boxes | Home server | Untested | Untested |
| Samsung Tizen (unofficial Kodi) | Not supported | Not supported | Not supported |

Times are from pressing the key to seeing the cards, with the cast photos already saved, measured on a weak CPU: 2 cores of a 2016 laptop CPU (Intel i5-7200U), on LibreELEC and, for the Android row, on the Debian server the Android TV used. ² Android was tested on a Sony Android TV with Kodi 22; Fire TV and Shield were not tested. Video file spends most of that time decoding the video from the last keyframe up to the paused frame, so a faster CPU should shorten it; the 4K times are for an episode streamed from a web link, and the first X-Ray of a video can take a second or two longer. On Android, Surface is what gives smooth 4K and HDR or Dolby Vision; turning it off makes Screen work but can cost playback quality.

#### Engine on the Kodi device

1. Open **Add-ons → Program add-ons → Kodi X-Ray → Finish Setup**.
2. Enter your TMDb key or token.
3. Let **Finish Setup** download the engine. X-Ray checks the download before using it.

#### Engine on a home server

The server has to be awake while you watch. One server can serve every Kodi device in the house.

1. Install the server:
   - **Windows 10/11 (x86-64):** run [KodiXRayServerSetup.exe](https://github.com/TheGed/kodi-xray/releases/latest/download/KodiXRayServerSetup.exe), enter your TMDb key when asked, and note the address and access token it shows at the end.
   - **Linux server, NAS or VM (Docker):** follow the [Docker Compose instructions](docs/install.md#option-a-docker-compose-linux-server-nas-proxmox-vm). The image `ghcr.io/theged/kodi-xray` runs on `linux/amd64` and `linux/arm64`. The TMDb key goes in the server configuration.
2. In Kodi X-Ray, open **Settings → Setup → Where faces are checked** and choose **On my home network**.
3. Fill in **Server address** (with the port) and **Server access token**.

The [installation guide](docs/install.md) also covers Python with systemd and easier ways to type the token with a remote.

When setup is done, the start page shows **Ready**.

![Kodi X-Ray start page](docs/images/start-page.jpg)

## First use

Play a film or episode full screen and press **F4** or **blue**. The panel opens at the bottom with a status line and a progress bar. The director and writers appear as soon as their credits are available. The actor cards appear in the same panel as matching finishes. If a new title’s cast photos are still coming in, the bar shows **1/2 Getting cast photos** and then **2/2 Matching faces**. Choose **Show Now** with **OK** to see the matches available so far.

| Key or button | Action |
|---|---|
| **F4** / **blue** | Open X-Ray. Press it again or choose **Play** to resume. |
| **Arrow keys** | Move between cards and buttons. In **Cards** style, a row fits four actors and three crew members. Use **Left** and **Right** at the ends of a row, or the on-screen arrows, to page through more. |
| **OK** | Select a card or button. On a person, **Playback** settings decide what opens. |
| **F1** / **red** | Open **All Cast**. In an episode’s cast view, switch to **Episode Cast**. |
| **F2** / **green** | Switch between **Cards** and **Faces**. In an episode’s cast view, switch to **Whole Series** when available. |
| **F3** / **yellow** | Show or hide match scores. |
| **Back** | Go back from **All Cast** or **X-Ray Info**, close the panel, or cancel while X-Ray is working. |

To open **X-Ray Info** when you select a person, set **Settings → Playback → Show X-Ray Info first** to **Always** or **Local videos only**. In X-Ray Info, use **Up** and **Down** to scroll a long biography. Choose **Open** or a **Known For** title to follow it to the destination set under **Person page**.

| Faces | Cards |
|---|---|
| ![Faces view in Only Murders in the Building](docs/images/series-faces.jpg) | ![Cards view in Only Murders in the Building](docs/images/series-cards.jpg) |
| **Episode Cast** | **Whole Series** |
| ![Episode cast in billing order](docs/images/series-episode-cast.jpg) | ![Series cast sorted by episode count](docs/images/series-whole-series.jpg) |

## Settings

| Tab | What you can change |
|---|---|
| **Setup** | Choose **Where faces are checked**. Set the **TMDb API key or token** for the local engine, or enter the **Server address** and **Server access token**. You can also **Download or update face engine**, set **Update face engine automatically**, set the **Cache size** in MB (on this device or on the server, 100 MB by default), or **Clear saved data**. |
| **Playback** | Set **Picture source** ([Screen or Video file](#2-pick-your-setup)), **Choose X-Ray button**, **Show X-Ray when I pause**, **Shortcut labels**, **Show X-Ray Info first**, and **Person page**. **Person page for local videos** sets the destination for your own files when **Person page** is set to **Auto (where the video came from)**. |
| **Panel** | Set **Panel style**, **Panel opacity**, and **Colours**. Choose whether to show **Character names**, **Photos**, **Director and writers**, and **Show match score**. Set **Match score format** to **Percent** or **Statistics**. |

The start page’s **Storage** row shows how much space X-Ray uses and gives you access to **Clear saved data** and **Remove face engine** when applicable. See the [add-on guide](docs/kodi-addon.md#settings) for the full settings list.

![The four panel colour themes](docs/images/themes.jpg)

## How well it recognises people

- **Recent films and series:** correct matches usually score 50–80%.
- **Older films:** less reliable. TMDb photos mostly show actors as they look today, so a face from a 1970s film may reach only 20–35% and show as *Possible*.
- **Small faces:** X-Ray finds faces from about 28 pixels, and anything under 42 pixels shows only as *Possible*.
- **One frame:** every match comes from the single paused frame.
- **Series:** X-Ray also fetches the rest of the show's cast in the background, so it can spot people in recaps and flashbacks. It shows them only as confident matches.

The score is the similarity between the face on screen and the actor's reference photos, not a probability.

## Updating and changelog

| Component | Version in this release | How to update |
|---|---|---|
| Kodi add-on | **1.1.0** | Through the **Kodi X-Ray Repository** |
| Face engine and Docker image | **19** (`engine-v19`) | On-device engines update automatically while nothing is playing if enabled. For Docker, pull the new image and recreate the containers. |
| Windows server | **9** (`server-v9`) | Use **Check for Kodi X-Ray Server Updates** in the Windows Start menu. |

Open **Check for Updates and See Changelog** on the Kodi X-Ray start page. It shows the installed changelog when you’re up to date, or what changed in the newer version before asking Kodi to check for the update. If automatic add-on updates are off, open the add-on’s page in Kodi and choose **Update**.

See the [changelog](CHANGELOG.md) for release history and the [installation guide](docs/install.md) for server updates.

## Troubleshooting

Start with **Kodi X-Ray** in your add-on list. Its start page checks the setup and shows the next step. During playback, X-Ray reports problems in amber in its own panel in place of Kodi pop-up notices. A problem detected in the background appears above the panel the next time you open it.

For repository errors, connection problems, Android capture and other messages, see the [troubleshooting guide](docs/troubleshooting.md).

## Privacy

Face matching runs on your Kodi device or on the server you set up on your home network. In **Screen** mode, Kodi sends the captured picture to the engine. In **Video file** mode, the engine reads the video data it needs through a temporary private address provided by Kodi. Either way, the original stream links, embedded tokens and file-share passwords stay in Kodi.

The engine uses your TMDb API credential for metadata lookups, using identifiers such as TMDb or IMDb IDs, or title and episode details when needed. It downloads credits, reference photos and person information. TVmaze can supplement missing metadata. Video frames and face embeddings stay on your device or home server. Repository checks and software downloads also use the internet.

## What this fork has built

The original add-on (0.1.0) had the server read the same video file over NFS, set up in a Proxmox LXC container. Building on its engine and matching logic, this fork has grown into an add-on anyone can install from a Kodi repository:

- **Works with streams as well as your own files.** Kodi captures the paused picture itself, so streams and add-on videos work as well as your own files, and nothing about the stream leaves Kodi. *Picture source: Video file* reads the frame from the video instead: your own files over SMB, NFS, WebDAV, HTTP and FTP, and add-on streams that play from a web link, up to 4K Dolby Vision, in about 5–8 s for a 4K frame. It also works on Android with MediaCodec (Surface) on, where Kodi can't capture the picture.
- **No server needed.** On LibreELEC, CoreELEC, Linux and Windows (x86-64) the face engine runs on the Kodi device itself, downloaded and checked by the add-on: face matching takes about 0.3 s per 1080p frame on 2 cores of a 2016 laptop CPU (Intel i5-7200U). 64-bit ARM is experimental.
- **A server when you want one.** A one-click Windows installer with Start, Stop and Check for Updates in the Start menu, and a Docker image for x86-64 and 64-bit ARM.
- **A complete panel.** Two styles, four colour themes, X-Ray Info with biography and Known For, All Cast with episode and series casts, crew, page arrows, mouse support, and person pages in POV, Fen, Umbrella, TMDb Helper or your library.
- **Keeps itself current and tidy.** Add-on updates through the X-Ray repository, engine updates when nothing plays, and saved data that behaves as a cache, so the device never fills up.
- **Tested.** About 690 automated tests (add-on and engine), 15 engine releases built and smoke-tested on GitHub for Linux, Windows and ARM, and every release checked by hand on LibreELEC (and on a Windows PC since Windows support arrived).

## Status

This is add-on 1.1.0 with engine 19. Every release was tested on LibreELEC 13 (Kodi 22, Estuary, x86-64, a virtual machine with 2 cores of an Intel i5-7200U), with the engine both on the device and on a Debian 12 server: both panel styles, all four themes, page arrows, X-Ray Info, All Cast with episode and series casts, person pages in POV, TMDb Helper and the Kodi library, engine and add-on updates, and storage clean-up.

*Picture source: Video file* was tested from Kodi 22 on Windows, on LibreELEC and on a Sony Android TV against SMB, NFS, WebDAV, HTTP and FTP sources on a Debian server, including 4K Dolby Vision files, with the engine on the device and on the server. A 4K Dolby Vision episode streamed from a web link through a video add-on was also tested: on LibreELEC with the engine on the device, and on the Sony Android TV with MediaCodec (Surface) on and the engine on the Debian server.

On the Sony Android TV (Kodi 22, MediaCodec (Surface) on by default) Screen can't capture the picture, and X-Ray says so; Video file works there, and so does Screen with Surface turned off. The TV's remote colour buttons were tested too.

Not tested yet: a CEC or IR remote's colour buttons (only an Android TV remote and a keyboard), Fen and Umbrella person pages, streams from other services, skins other than Estuary (the panel uses Estuary's font names), and any ARM device (the 64-bit ARM engine is experimental: reports are welcome).


## Building and contributing

Issues and pull requests are welcome. See the [add-on developer notes](docs/kodi-addon.md#for-developers), the [add-on packaging script](infra/packaging/build-addon.sh), and the [Docker build instructions](docs/install.md#option-a-docker-compose-linux-server-nas-proxmox-vm). The [upstream README](docs/upstream-readme.md) documents the original NFS file mode and Proxmox LXC deployment.

## Licence

Kodi X-Ray is released under the MIT licence. [LICENSE](LICENSE)

## Credits

- Kodi X-Ray is a fork of the original add-on and face engine from [Zewkin/kodi-xray](https://github.com/Zewkin/kodi-xray).
- The face engine uses YuNet and SFace from [OpenCV Zoo](https://github.com/opencv/opencv_zoo).
- Metadata and images come from [TMDb](https://www.themoviedb.org/) and [TVmaze](https://www.tvmaze.com/). This product uses the TMDb API but is not endorsed or certified by TMDb.
- The fork was developed with [Claude Code](https://claude.com/claude-code), with help from OpenAI Codex on parts of the panel design. The maintainer directed the work and tested releases on real hardware.
