# Changelog

Add-on versions are the Kodi add-on (installed from the X-Ray repository). The face engine
(`engine-vN`, also the Docker image `ghcr.io/theged/kodi-xray`) and the Windows server
(`server-vN`, KodiXRayServerSetup.exe) have their own numbers.

## Add-on 1.0.6.2

- **X-Ray's key map is left as you chose it.** 1.0.6 and 1.0.6.1 added the Android keyboard
  twin of a remote colour button to `xray.xml` itself. That twin now lives in its own file,
  `xray-android.xml`, written only on Android, and `xray.xml` goes back to how it was:
  F4 and the blue button, or the key you chose. A key map 1.0.6 left with the blue button
  alone gets F4 back.
- Kodi didn't always reload its key maps while it was installing the update, so F4 could
  stay missing until a restart: X-Ray reloads them once more ten seconds after it starts.

## Add-on 1.0.6.1

- **F4 works again.** When 1.0.6 added the keyboard twin of the remote's blue button (for
  Android), it rewrote X-Ray's key map with the blue button alone, so F4, the default
  keyboard key, stopped opening X-Ray. 1.0.6.1 keeps every mapping and puts F4 back where
  1.0.6 removed it.

## Add-on 1.0.6, engine 14, Windows server 4

- **Android: says why the picture can't be captured** ([#1](https://github.com/TheGed/kodi-xray/issues/1)).
  Kodi on Android plays video through *MediaCodec (Surface)* by default, which sends the
  picture straight to the display hardware, so Kodi has no frame to give X-Ray. When a
  capture comes back empty there, X-Ray now says so and names the two ways out:
  *Picture source: Video file*, or turning Surface off. Reproduced and tested on a Sony
  Android TV with Kodi 22.
- **The TMDb key stays out of the server's logs** ([#2](https://github.com/TheGed/kodi-xray/issues/2)).
  With a short v3 API key, the Docker and systemd server logged every TMDb request URL,
  key included, because its API server and gallery worker didn't quiet httpx. Every entry
  point now does, and any `api_key=` value is removed from log lines and error messages.
  If those logs went anywhere else, regenerate the v3 key on TMDb.
- **Android TV remotes.** Kodi on Android receives a remote's colour buttons as keyboard
  keys, so the default blue X-Ray button opened Kodi's Pictures window there, and the red,
  green and yellow buttons opened its TV, Videos and Music windows instead of working in
  the panel. The blue button now opens X-Ray, and from the X-Ray press until the panel
  closes red, green and yellow are All Cast, Style and Score; afterwards they do what Kodi
  does with them.
- **Panel placement.** Only faces that get a card (recognised or *Possible*) can move the
  panel to the top; faces nobody matched no longer do. The top panel starts at the screen
  edge: Kodi's own bar is closed while X-Ray is open, so no space is kept for it.

## Windows server 3

- **Check for Kodi X-Ray Server Updates** in the Start menu: finds the newest server on
  GitHub, checks the download's SHA-256 and installs it over the old one, keeping the TMDb
  key, access token and saved data. Includes engine 13.

## Add-on 1.0.5

- Fixes a Kodi crash that could happen now and then while X-Ray paused or started a video,
  in either picture source (seen on LibreELEC and Windows with Kodi 22). The add-on made a
  short-lived Kodi Monitor or Player object on many calls; Kodi queues every event to all of
  them and could run that queue on one that had just been freed. It now keeps one Monitor
  and controls playback through JSON-RPC.

## Add-on 1.0.4, engine 13, Windows server 2

- **Picture source: Video file** (*Settings → Advanced*). The face engine reads the paused
  picture from the video file itself instead of a screenshot. The add-on serves just the
  playing video from Kodi, so every source Kodi plays from works (SMB, NFS, WebDAV, HTTP,
  FTP, local disks) with the passwords already saved in Kodi; they never leave it. The engine
  gets a random address, valid only for that video while it plays; requests from the
  internet are refused. Works with the engine on the device (engine 13) and on a server.
  Screen stays the default; the two never stand in for each other, and an engine or server
  too old for Video file says so instead of quietly using Screen. Not for Live TV or disc
  images (ISO). New engine endpoint: `POST /api/v1/xray/video`.
- **Saved data is a cache.** Under 300 MB free, on the device or the server, the oldest
  results, titles and photos are deleted first (the title opened last always stays) and
  X-Ray keeps working; panel photos likewise, least recently used first.
- Windows: an engine update no longer needs Kodi closed; the running engine is swapped
  only after the new one is unpacked and checked. Engine archives with unsafe file names
  are refused.
- Known For opens the right film in your library when two share a title (by year).
- Windows server: its data folder gets its own permissions and Setup refuses one a standard
  user tampered with; the token stays out of logs and away from other programs on the
  port; the firewall rule covers private networks only; a silent update over an existing
  server shows no windows, and a server that fails to start fails Setup with the reason.

## Add-on 1.0.3, engine 12

- Experimental: *On this device* on 64-bit ARM (LibreELEC 12+ on Raspberry Pi 4/5,
  CoreELEC Amlogic-no). The server image is built for `linux/amd64` and `linux/arm64`.

## Add-on 1.0.2

- The mouse works in the panel. Back from a person page in your library brings the panel
  back as it was. Moving the mouse while faces are checked no longer hides the panel. The
  server address and token show as soon as you choose *On my home network*.

## Add-on 1.0.1, Windows server 1

- Windows: the face engine runs on the PC itself (*On this device*), and a Windows PC can
  serve other Kodi devices with a one-click installer.

## Add-on 1.0.0

- X-Ray Info (biography, age, Known For); page arrows when more than three people are on
  screen; Check for Updates on the start page; never fills the device's storage; four
  colour themes.
