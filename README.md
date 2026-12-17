# Kodi X-Ray

**One click and put names to faces**

Press the X-Ray button while watching a movie or a TV show: it pauses and shows the actors on screen, the characters they play, and who directed and wrote it. It's F4 on a keyboard and the blue button on a remote. You can change it to any button you like, or have X-Ray open every time you pause, which is handy with a phone app or a remote with few buttons.

![Kodi X-Ray putting names to the faces in The Martian](docs/images/panel-faces.jpg)

> **Android TV · Keep MediaCodec (Surface) on**
>
> ~~Turn Surface off to use Screen capture.~~ On supported Android devices, **Screen capture** now takes a screenshot of the paused video without reopening it. Leave Kodi’s hardware acceleration on.
>
> **Automatic** is the default on new installs. It tries Screen capture first. If capture fails twice with the same decoder, X-Ray remembers to use **Video file** for that decoder. Updating keeps your current **Picture source**. You can change it in **Settings → Playback**.

## About this project

Kodi X-Ray is a passion project. I had long wanted X-Ray in Kodi, and looking for it led me to [Zewkin/kodi-xray](https://github.com/Zewkin/kodi-xray). This is a fork of it: without Zewkin's add-on and first face engine, I would never have started. The aim is X-Ray that needs little disk space and little computing power. Every suggestion is welcome, and so are test reports from devices we don't have.

**What this fork adds**

- **Screen capture** for movies and TV shows, including streams.
- **The exact frame from the video file,** from any source Kodi plays from, with **Video file**.
- **No server needed** on LibreELEC, Linux and Windows PCs.
- **A smaller, faster engine that uses no RAM while nothing plays.**
- **A complete panel.** Two styles, four colour themes, crew, All Cast, and X-Ray Info with biography and Known For.
- **Installs and updates from a Kodi repository.**

For the details, see [Why it's built this way](#why-its-built-this-way).

| Cards | X-Ray Info |
|---|---|
| ![Actor cards in a row, with the crew on the right](docs/images/panel-cards.jpg) | ![A person's biography, age and Known For titles](docs/images/person-info.jpg) |
| **All Cast** | **Crew Info** |
| ![The movie's cast in billing order](docs/images/all-cast.jpg) | ![The director's page: biography and Known For titles](docs/images/crew-info.jpg) |

*The Martian (2015) in Kodi 22 on LibreELEC 13 with the Estuary skin.*

## Where it works

| Kodi device | Engine | Picture source |
|---|---|---|
| LibreELEC, Linux or Windows PC | Internal or External | Screen capture or Video file |
| Android TV, Google TV,<br>Fire TV, Nvidia Shield | External | Screen capture with Surface on, or Video file |
| Raspberry Pi 4/5, CoreELEC<br>(64-bit ARM)<br>*Should work · testing welcome* | Internal or External | Screen capture or Video file |
| macOS, Apple TV, iOS,<br>32-bit ARM<br>*Should work · testing welcome* | External | Screen capture or Video file |

We tested Screen capture with **MediaCodec (Surface)** on in Kodi 22 on a Sony Android TV. The Android helper supports 32-bit and 64-bit ARM devices running Android 8 or later with a compatible Kodi 22 build. [Reports from other Android devices are welcome](https://github.com/TheGed/kodi-xray/issues/3).

**Video file** opens the video at its source. It works with seekable video files and web links. Live TV, disc images and HLS/DASH streams need Screen capture.

**Tested before every release**

*Home servers*
- Debian 13 with Docker, on 2 cores of an Intel i5-7200U
- Windows 11 with the X-Ray Server app, on an AMD Ryzen 5 7600

*Kodi devices*
- LibreELEC 13 (Kodi 22) on 2 cores of an Intel i5-7200U: internal engine and both home servers
- Sony Android TV (Kodi 22): both home servers

Every release is checked with a movie and a TV show, each from a local file and from a web stream.

**Time from button press to cards** (sample runs with cast photos already saved)

| Setup | Time |
|---|---|
| LibreELEC, internal engine, Screen capture | 2–3 s |
| LibreELEC, internal engine, Video file (4K web stream) | about 4 s (3–6 s) |
| Sony Android TV, Debian server, Video file (4K web stream) | 3–5 s |
| Sony Android TV, Windows server, Video file (4K web stream) | 3–4 s |

With **Video file** selected, the engine starts opening the video during playback. The first result can take longer if you press X-Ray early. Times vary with disk speed, network traffic and server load.

## Limits we've lifted

- **Screen capture** works with streams as well as local files. On supported Android devices it can capture the video with MediaCodec (Surface) on.
- **Internal engine** runs on Windows and Linux, including 64-bit ARM Linux.
- **Video file** uses PyAV to read the paused frame. The engine can open the video ahead of your first press.
- **The engine** takes about 110 MB to download and 227 MB on disk. The Internal engine stops after playback. Home servers keep a small listener running.

## Help us test

We can't test every device and stream. If you have one of these, please tell us how it went in its issue: your device, Kodi version, engine and picture source.

- [Android TV, Google TV, Fire TV or Nvidia Shield](https://github.com/TheGed/kodi-xray/issues/3)
- [Raspberry Pi 4/5 or CoreELEC with the internal engine](https://github.com/TheGed/kodi-xray/issues/4)
- [macOS, Apple TV or iOS](https://github.com/TheGed/kodi-xray/issues/5)
- [Video file with streams from other add-ons](https://github.com/TheGed/kodi-xray/issues/6)
- [Remote colour buttons over CEC or IR](https://github.com/TheGed/kodi-xray/issues/7)
- [Skins other than Estuary](https://github.com/TheGed/kodi-xray/issues/8)
- [Person pages in other add-ons](https://github.com/TheGed/kodi-xray/issues/9)

## Install

**You need** Kodi 22 and a free TMDb **API Key** or **API Read Access Token**: [sign up](https://www.themoviedb.org/signup), then request one as a *Developer* under [Settings → API](https://www.themoviedb.org/settings/api). The internal engine needs about 650 MB of free disk space while it installs, takes 227 MB once installed, and uses no RAM while stopped: it starts with a video and stops 90 s after it. While a video plays it uses about 300 MB with Screen capture (up to about 385 MB while it checks a frame), and about 630 MB with Video file, which keeps the video open for a fast X-Ray. X-Ray caches cast photos and face data. The device and server each have a 100 MB limit by default. The range is **20–200 MB on the Kodi device** and **10–200 MB on the server**. X-Ray removes the least recently used titles first.

**1. Add the repository and install X-Ray**

1. **Settings → System → Add-ons**: turn on **Unknown sources**.
2. **Settings → File manager → Add source**: select `<None>`, enter `https://theged.github.io/kodi-xray/` and name it `kodi-xray`.
3. **Settings → Add-ons → Install from zip file → kodi-xray** → `repository.kodi-xray.zip`.
4. **Install from repository → Kodi X-Ray Repository → Program add-ons → Kodi X-Ray → Install**.

**2. Set up the engine**

Open **Kodi X-Ray**. First Setup checks your device. Use **Continue in Kodi** with your remote, or scan the QR code if Kodi’s web server is on. The address below it opens X-Ray on your Kodi device. If prompted, use your Kodi web server credentials. You can manage web access in **Kodi → Settings → Services → Control**.

- **Internal engine** runs on supported Kodi devices. Confirm your TMDb API key or token and follow the prompts to install the engine. You can also choose an External engine.
- **External engine** runs on a computer in your home. On Windows, open [KodiXRayServerSetup.exe](https://github.com/TheGed/kodi-xray/releases/latest/download/KodiXRayServerSetup.exe) and choose a password in the **Kodi X-Ray Server** app. On a Linux server or NAS, follow the [Docker instructions](docs/install.md#option-a-docker-compose-linux-server-nas-proxmox-vm). On a trusted home network, set the first Docker password within 15 minutes of startup. The first person to set one controls the server.

For an External engine, enter its address and password once on each Kodi device. Switch saved connections in **Settings → Setup → Manage servers**. Choose **Picture source** and your shortcut labels. **Finish Setup** takes you back to the start page. If you leave early, open **Finish Setup** to continue. See the [installation guide](docs/install.md) for pairing and recovery.

![Kodi X-Ray start page](docs/images/start-page.jpg)

## Keys

Play a movie or a TV show full screen and press the X-Ray button, or just pause if **Show X-Ray when I pause** is on. On a new title the panel shows the cast photos as they arrive; press **OK: Show Now** to see the matches so far.

**Your keys, your choice.** In **Settings → Playback**:
- **Choose X-Ray button**: any key or remote button opens X-Ray.
- **Show X-Ray when I pause**: X-Ray opens every time you pause, with no button at all. Handy with a phone app or a remote with few buttons. **Pause delay** sets how long it waits after pausing.
- **Choose panel style button** and **Choose match score button**: your own buttons for Cards or Faces and for match scores.
- **Shortcut labels**: the panel shows F1–F3 or the red, green and yellow buttons. Both work either way.

| Key | What it does |
|---|---|
| **F4** / **blue** (or your X-Ray button) | Pause and open X-Ray; press again to close it and play |
| **Arrows** / **OK** | Move between cards; OK opens X-Ray Info or a person page |
| **F1** / **red** | All Cast (in a TV show: Episode Cast) |
| **F2** / **green** | Cards or Faces (in a TV show's cast: Whole Series) |
| **F3** / **yellow** | Show or hide Match details |
| **Menu** / **C** | Cards or Faces |
| **Play** / **Pause** | Close the panel and play |
| **Back** | Go back, close, or cancel |

The panel opens at the bottom and moves to the top when that covers fewer faces. **Faces** shows up to eight people; with more, X-Ray uses **Cards**. The first time you open a title, X-Ray fetches the cast photos: the main actors are ready in a few seconds, a whole movie cast in about a minute.

| Faces | Cards |
|---|---|
| ![Faces view in Only Murders in the Building](docs/images/series-faces.jpg) | ![Cards view in Only Murders in the Building](docs/images/series-cards.jpg) |
| **Episode Cast** | **Whole Series** |
| ![Episode cast in billing order](docs/images/series-episode-cast.jpg) | ![Series cast sorted by episode count](docs/images/series-whole-series.jpg) |

## Settings

| Tab | What you can change |
|---|---|
| **Setup** | Where faces are checked (internal or external engine), TMDb key, saved servers, engine updates, cache size, clear saved data |
| **Playback** | Picture source, X-Ray button, Show X-Ray when I pause, panel style and match score buttons, shortcut labels, what OK opens on a person (X-Ray Info or a person page) |
| **Panel** | Style, opacity, colours, character names, photos, director and writers, match score, face outlines |

A few more (connection timeout, custom engine file, engine port) show at Kodi's **Advanced** settings level. Every setting is in the [add-on guide](docs/kodi-addon.md#settings). If something doesn't work, the start page checks your setup and the [troubleshooting guide](docs/troubleshooting.md) covers the rest.

![The four panel colour themes](docs/images/themes.jpg)

## How well it recognises people

- **Recent movies and TV shows:** correct matches usually score 50–80%.
- **Older movies:** cast photos show actors as they look today, so a face from the 1970s may reach only 20–35% and show as *Possible*.
- **When it says *Possible*:** a score under 36%, or a small face. Faces are measured in the 1920-pixel-wide picture X-Ray checks: they are found from about 28 pixels wide, and under 42 pixels they show only as *Possible*, whatever the score. So a small face at 55% can be *Possible* while a larger one at 39% isn't.
- **TV shows:** X-Ray also knows the rest of the show's cast, so it can spot people in recaps and flashbacks, but only as confident matches.

The score is how similar the face on screen is to the actor's photos, not a probability.

## Updating

| Part | Version | How it updates |
|---|---|---|
| Kodi add-on | **1.4.6** | Through the Kodi X-Ray Repository |
| Engine and Docker image | **29** | Internal engine: by itself while nothing plays. Docker: pull the new image and recreate the containers |
| Windows server | **20** | Open **Kodi X-Ray Server → Updates → Check for Updates** |

**Check for Updates and See Changelog** on the start page shows what changed and asks Kodi to check its repositories if an update is available.

**1.4.6** · With engine 29, the panel opens sooner after a press, especially on small servers. You’ll see fewer wrong Possible cards. **1.4.5** · The panel stays on top of Kodi’s playback bar and no longer blinks. **1.4.4** · The first press after a seek finds the faces, and Android TV pictures keep their real shape. **1.4.3.2** · Buttons in Settings open on top of Settings, and Back returns to where you were. **1.4.3** · In the Web UI, Back and your phone’s back gesture return to the page you came from. Change a saved server’s TMDb key with that server’s password, and switch to a ready engine without repeating First Setup.

If you’re upgrading from before 1.4.0, update the server and all Kodi devices together. Run First Setup once on each device. Your preferences stay in place. [Full changelog](CHANGELOG.md).

## Privacy

Faces are matched on your Kodi device or on your own home server. With **Screen capture**, Kodi sends the paused picture to the engine; with **Video file**, the engine reads the frame through a temporary private address from Kodi. Stream links, tokens and share passwords stay in Kodi, and frames and face data stay on your device or server. The engine asks TMDb (and TVmaze for gaps) for credits and cast photos, by title ID or by title, and keeps your TMDb key out of its logs. Repository checks and downloads also use the internet.

## Why it's built this way

- **Screen capture takes a screenshot.** When you press the button, Kodi takes a screenshot of the paused video and sends it to the engine. This also works with streams when the player allows capture.
- **Video file opens the file where it is.** The original add-on could only read files on a server over NFS. **Video file** opens the video directly at its source and reads the paused frame from it. It works with every source Kodi plays from (local disks, SMB, NFS, WebDAV, HTTP and FTP) and with add-on streams that play from a web link, up to 4K Dolby Vision. Share passwords and stream links never leave Kodi.
- **Screen capture on Android.** With MediaCodec (Surface) on, Kodi sends video straight to a separate surface. X-Ray uses Android’s PixelCopy to get the paused picture from that surface. It sends the picture to your External engine for recognition.
- **PyAV reads the paused frame.** It jumps to the keyframe before the paused moment and decodes only from there. It gets the exact same frame about three times faster than OpenCV's video reader.
- **Smaller builds save space.** Stock OpenCV and PyAV each include a full copy of FFmpeg. We rebuilt OpenCV with just what's needed to detect and recognise faces and read pictures, and rebuilt PyAV with an FFmpeg that only decodes. The engine takes 227 MB installed instead of 295 MB.
- **YuNet and SFace handle faces.** These small models come from the original engine and run on an ordinary CPU without a graphics card.
- **The engine runs alongside Kodi where it can.** Most people don't have a home server, so the engine runs alongside Kodi on LibreELEC, Linux and Windows PCs. Android doesn't let apps run downloaded programs, so Android devices use a home server. The one-click installer turns a Windows PC into one.
- **The add-on is pure Python.** Kodi has no portable way to bring packages like OpenCV to every device, so the add-on only talks to the engine, a separate program with its own Python. The add-on is the same on every Kodi device.
- **TMDb supplies the cast.** It has the cast, characters and photos for a movie or a TV show, using the IDs Kodi's library usually has. TVmaze fills in the gaps.
- **The engine runs only while it's needed.** Kodi boxes have little RAM, so the internal engine starts with a video and stops 90 seconds after it; at Kodi start it runs once to check its face models. A home server keeps only a small listener (about 30 MB) on its port and starts the engine at the first request, in under a second on a PC; a playing video keeps it awake. With Video file, the engine keeps the video open during playback so it can go straight to the paused frame.
- **Everything it saves is cached.** Small Kodi boxes have little storage, so there's a size limit for cast photos and face data. The oldest titles go first.

## Building

Issues and pull requests are welcome: [add-on developer notes](docs/kodi-addon.md#for-developers), [packaging script](infra/packaging/build-addon.sh), [Docker build](docs/install.md#option-a-docker-compose-linux-server-nas-proxmox-vm). The [upstream README](docs/upstream-readme.md) covers the original NFS setup.

## Licence and credits

MIT licence: [LICENSE](LICENSE).

- The original add-on and first face engine: [Zewkin/kodi-xray](https://github.com/Zewkin/kodi-xray).
- Face detection and recognition: YuNet and SFace from [OpenCV Zoo](https://github.com/opencv/opencv_zoo).
- Metadata and images: [TMDb](https://www.themoviedb.org/) and [TVmaze](https://www.tvmaze.com/). This product uses the TMDb API but is not endorsed or certified by TMDb.
- Developed with [Claude Code](https://claude.com/claude-code), with help from OpenAI Codex on parts of the panel design. The maintainer directed the work and tests every release on real hardware.
