# Changelog

The Kodi add-on, installed from the X-Ray repository, has its own version number. The face
recognition engine is versioned as `engine-vN` and is also available as the
`ghcr.io/theged/kodi-xray` Docker image. Starting with version 30, the Windows server
(`server-vN`, installed with `KodiXRayServerSetup.exe`) uses the version number of the engine it
includes. Server-only fixes add a second version number, as in `30.1`.

## Add-on 1.7.0.3, engine 37, Windows server 37

- X-Ray guesses less often. To show a **Possible** name, the top match now needs a clear lead over
  the next cast member. Before, 30% similarity was enough even when several people scored about the
  same, so X-Ray often gave names to strangers and people in crowds.
- In our test of 1,732 movie frames, incorrect Possible names dropped from 145 to 23. X-Ray also
  dropped 20 of the 67 correct Possible matches, mostly for faces in shadow, blurred faces, or faces
  turned away. It kept all but one of the 911 correct sure matches.
- In our test of 122 pictures of patterns, backs of heads, and other things that aren’t faces, X-Ray
  used to show 5 names. It now shows none.
- X-Ray now recognises an actor as the same person when one source spells their name with an accent
  and another leaves it out. The difference could turn a good match into a Possible match.
- The AV1 video decoder now uses dav1d 1.6.0.

## Add-on 1.7.0.2

- When Kodi knows the release date, X-Ray Info shows how old someone was when the movie came out or
  the episode aired. For example, it might say “Age 32 when it came out”.
- Age now appears before a shorter birth date, so long month names no longer cut off the age.

## Add-on 1.7.0.1

- On a phone, tablet or any screen that isn’t 16:9, the outlines and cards in Faces now line up with
  the faces. Before, faces near the edges had their outline beside them.

## Add-on 1.7.0, engine 36, Windows server 36

The Internal engine now runs on Android, so X-Ray can run without a home server.

- On Android 10 or later with an ARM processor, open Kodi X-Ray and choose Internal engine in First
  Setup or in Settings → Setup. The download is about 80 MB, and the engine takes up about 150 MB
  once installed (120 MB on 32-bit Kodi). Use the same buttons as on other devices to install,
  update, and remove it.
- The External engine works the same way as before on Android.
- To remove the Internal engine on Android, choose Remove Internal engine in Settings before
  uninstalling the Kodi X-Ray add-on.
- Screen capture with MediaCodec (Surface) enabled now works in Kodi 21 on Android. It previously
  required Kodi 22.
- When more than 15 seconds had passed since the last X-Ray, the engine could keep reading the video
  file from its previous position instead of jumping to where playback was paused. This caused X-Ray
  to time out. Engine 36 fixes this on all devices.
- X-Ray now matches an actor listed only in Kodi’s library with the same actor from another movie or
  TV show, and uses all of their photos.

## Add-on 1.6.4, engine 35, Windows server 35

X-Ray loads the cast and photos for a new movie or TV show faster.

- Engine 35 loads the cast list for a new TV episode in 1.3 seconds (down from 5 to 18 seconds) and
  for a new movie in 0.3 seconds (down from 3 to 4 seconds). Measured on a home server using two
  cores of an Intel i5-7200U.
- The engine now loads photos for ten people at once, up from four. On a home server, the cast and
  all character photos for a new episode were ready in 26 seconds, down from 66. The Internal engine
  still pauses between photos on the Kodi device to keep playback smooth.
- The first time you open a movie, X-Ray loads character photos from that movie without waiting for
  the search across other titles in the franchise to finish.
- During add-on playback, X-Ray asks Kodi about the video once, and again only when its details
  change. Each request took about 0.7 seconds in a test. Previously, X-Ray asked on every press,
  twice for a TV episode.
- The guide now explains the Photos tab in X-Ray Info.

## Add-on 1.6.3, engine 34, Windows server 34

X-Ray now has character photos for more people in TV shows.

- Engine 34 gets character photos for TV shows from both TheTVDB and TVmaze. X-Ray previously used
  TheTVDB only for movies. TVmaze often lacks character photos for actors who joined a show later.
  In a test of 17 episodes across six TV shows, 53 of the 86 people listed first now have a
  character photo, up from 42. In Silo, all ten have one, up from three.
- When you open an episode, X-Ray looks up the TV show on TheTVDB at most once a month. It saves
  the list for other episodes.
- X-Ray gets the new character photos the next time you open an episode.

## Add-on 1.6.2, engine 33, Windows server 33

A full review of the add-on and engine fixed issues with home server connections, missing cast photos, and X-Ray when the engine updates or Kodi takes longer to pause.

- An External engine keeps responding if a Kodi device loses power or its network connection
  during a request. The engine still sleeps and wakes as usual.
- An External engine checks that a device is linked before it accepts any data from it.
- If a photo site doesn’t respond, engine 33 retries the missing cast photos when you reopen the
  movie or TV show at least an hour later. Previously, those photos could stay missing.
- Actors with the same name in a movie or TV show now keep their own photos.
- If the Internal engine updates while X-Ray is looking for faces, X-Ray retries with the new
  engine. Previously, the panel stayed on "Finding faces". If the engine fails to start, X-Ray
  tries again each time you press X-Ray. The engine keeps running while an update waits for the
  video to end.
- With Video file, X-Ray waits for Kodi to pause the video before looking for faces.
- If you change a setting in the Web UI while the start page is open on the TV, opening Settings
  on the TV keeps the new value.
- If All Cast fails to load, X-Ray tries again the next time you open it. A list that has already
  loaded stays available.
- Faces stays selected even when there isn’t room for it in the picture. The panel returns after
  you leave a person page, however long it was open.
- F1 to F4 and the colour buttons already have functions in the panel, so you can no longer assign
  them as extra keys for the panel style or Match details.
- Kodi closes faster on Linux and Android when an engine download gets stuck.

## Add-on 1.6.1, engine 32, Windows server 32

X-Ray now uses character photos from other movies and TV shows in the same franchise, and leading actors get up to five TMDb photos again.

- If a movie has no character photo for a role, engine 32 uses photos of the same actor playing
  the same character in other titles in the franchise. TheTVDB has a character photo for only
  one person in Spider-Man: Brand New Day, but it has several photos of Hulk from earlier
  movies. Of five saved frames of Hulk from this movie, X-Ray recognised Mark Ruffalo in none
  before the update and in four after it. X-Ray added no incorrect names across our 28 test
  frames from the movie.
- X-Ray takes these photos only from titles on the same official TheTVDB list, such as Marvel
  Cinematic Universe. Live-action movies never use drawings from animated titles.
- When you first opened a movie or TV show, X-Ray sometimes kept just one photo of a leading
  actor, even when TMDb had more. X-Ray had already finished with those actors by the time the
  TMDb cast list arrived. Engine 32 now gets the remaining photos. For movies and TV shows
  you've opened before, it gets them the next time you open them, so you may see that X-Ray is
  getting photos again.
- X-Ray also checks movies you've opened before once more for character photos.

## Add-on 1.6.0, engine 31, Windows server 31

When you press X-Ray during a paused movie or TV show, you can now open the Photos tab on a person's X-Ray Info card to see every photo X-Ray saved for them.

- The Photos tab shows the actor's own photos in one row and photos of their characters in
  another. Each photo shows where it came from (TMDb, TVmaze or TheTVDB). Character photos also
  show which movie or TV show they belong to, since they're used only there. If X-Ray found no
  clear face in a character photo, it says **Not Used**.
- The card still opens on Info. Press F2 or the green button, or press Up and then OK, to open
  Photos. Press OK to enlarge a photo, Left or Right to go through the photos, and Back to
  return. The Photos tab needs engine 31. With an older engine, the card looks as before.
- If you press X-Ray while Kodi is still seeking, X-Ray now answers for the new position.
  On our LibreELEC box, we pressed X-Ray at six points during a seek in each of two videos.
  X-Ray answered 6 out of 12 times before the fix and all 12 times after it.
- With Picture source set to Automatic or Screen capture, if you press X-Ray within about a
  second after seeking while paused, it now reads the picture at the new position. On
  LibreELEC/Linux, it could read the previous picture and show the wrong people. In our tests
  this happened on 9 of 16 presses before the fix and on none of 8 after it. Those presses now take
  about 0.2 seconds longer. Other presses are as fast as before.
- The selected tab's text now stands out in All Cast, and errors in the panel appear in their
  warning colour. Kodi had been keeping the old colour.
- Engine 31 no longer keeps a character photo under the wrong person's photos when it shows
  another actor from the same movie or TV show.
- Windows server 31 includes engine 31.

## Add-on 1.5.0, engine 30, Windows server 30

When you press X-Ray during a paused movie or TV show, engine 30 can recognise more actors in makeup, masks or costumes.

- Engine 30 downloads character photos from TheTVDB for movies and TVmaze for TV shows. These
  include looks such as the Joker, Batman's cowl, Gollum and Gimli. The photos download in the
  background after the normal cast photos, so a press never waits for them.
- The engine checks the actor's normal photos first and keeps the sure matches it finds there.
  If it finds no sure match, it tries character photos and shows a name only if the match is sure.
- Each character photo is used only for the movie or TV show it belongs to. The panel still shows
  the actor's normal photo.
- On our labelled test pictures from The Dark Knight and Spider-Man 3, correct sure matches rose
  from 44 to 54, with no new wrong names. The engine still often misses heavy masks like Batman's.
- Drawings and photos of another actor in the same role from TVmaze are now excluded from the
  actor's own photos. Engine 30 removes the old ones once after the update and gets fresh photos
  the next time you open that movie or TV show.
- A Possible card now needs a clear face. You'll see fewer wrong names for blurred faces and
  objects.
- On Android with a home server running engine 30, the add-on packs the screenshot without losing
  quality. It sends about 1.8 MB, down from 8.3 MB. On our Android TV, the screenshot reached the
  server about 0.1 second sooner. With an older server, it is sent as before.
- Engine 30 upgrades OpenCV from 4.14 to 5.1. It finds and recognises faces faster and returned the
  same names on our test pictures. On LibreELEC/Linux, the engine takes 212 MB once installed, down
  from 231 MB, and is about 10 MB smaller to download. On our Windows PC, the engine answered a
  press in about 75 ms, down from about 127 ms. On our 2-core Debian server, finding faces took 28
  ms, down from 36 ms. Recognising each face took 13 ms, down from 22 ms.
- With Picture source set to Video file, engine 30 rewinds further in .ts videos with keyframes 5 or
  10 seconds apart. It still shows the exact paused frame. In our test clip, all 48 pause positions
  now show a picture, up from 40.
- On Linux and Docker, the engine keeps less memory after preparing cast photos. On our Debian
  server, it kept about 240 MB, down from about 880 MB.
- Some TVmaze photos that failed to download now arrive.
- The Windows server now uses the same version number as the engine it includes. Windows server 30
  includes engine 30. Server-only fixes will be numbered 30.1 and so on.

## Add-on 1.4.6, engine 29, Windows server 20

The update aims to open the panel sooner after a press, especially on small servers.

- The add-on sends the screenshot as raw pixels before drawing the loading dock. It picks up a press
  up to about 75 ms sooner and draws the result as soon as the engine replies.
- Cast photos missing on the device download four at a time. Names and photos still appear together.
- In Cards, the add-on waits until you use Style to switch to Faces before working out the Faces
  layout.
- The add-on checks whether the internal engine is ready every 0.1 seconds during startup, down from
  every 0.5 seconds.
- Engine 29 replies before caching the answer and converts the picture faster. When nobody is
  upright, it rotates the frame to look for someone lying down only if a quick check finds a face.
- The engine skips saving an unchanged movie or TV show again on each press and skips comparing
  faces too small and too uncertain to show.
- On a 2-core Debian server, engine 29 took about 150 ms for a frame with one face, down from about
  290 ms with engine 28. A frame with no face took about 220 ms, down from about 600 ms.
- A press gets priority and can use up to four CPUs. Background cast photo work pauses while the
  engine answers and uses one CPU the rest of the time. It starts as soon as a new title arrives, up
  to a second sooner than before.
- A Possible match below 30% now needs at least 27% and an 8-point lead over the next actor, up from
  24% and 6 points. This means fewer wrong Possible cards.
- The Docker Compose file now gives the server two CPUs, up from 1.5, which the engine treated as
  one. The install guide explains how to choose the CPU limit.
- When setup has closed, the server's web setup page shows what to do next. On Docker, restart the
  container to open a new 15-minute setup window. On Windows, set the server password in the Kodi
  X-Ray Server app on that PC. For a Linux service, set the password on the server itself as shown
  in the install guide.
- Windows server 20 includes engine 29.

## Add-on 1.4.5

The panel stays on top of Kodi's own playback bar, and nothing in it is drawn again without a reason.

- The X-Ray panel opens in its own window, above Kodi's paused bar and add-on windows such as
  POV's. Kodi's own controls come back as before when the panel closes.
- Changing the style, turning pages, opening All Cast and coming back keep everything that
  stays in place, so names, photos and the focus no longer blink.
- Cast and crew names look the same: always bold. Only a name that does not fit gets smaller,
  never the others. Crew names keep a little space from the photo and the tile edge.

## Add-on 1.4.4, Web UI 1.0.3, engine 28, Windows server 19

The first press after a seek finds the faces, and the Android TV picture keeps its true shape.

- Screen capture waits while Kodi is still loading the picture after a seek or a start. Before,
  a press at that moment could send a picture without the video and find nobody.
- On Android with MediaCodec (Surface), a black frame or a busy moment no longer switches
  Automatic to Video file for good. That press is answered through Video file and the setting
  stays as it was.
- Engine 28 draws Android TV pictures back to the film's real shape (2.39:1, 4:3) before it
  looks for faces. Dolby Vision pictures from Android TV are handled as HDR, which removes
  false suggestions in dark backgrounds.
- Video file finds the exact frame in MPEG-TS files (TV recordings) too, and counts time the
  same way Kodi does.
- Turn the Web UI on or off in Settings → Setup → Web UI. When Kodi's web server is off, the
  start page says where to turn it on.
- Windows server 19 includes engine 28.

## Add-on 1.4.3.2, Windows server 18.1

- Buttons in Settings open on top of Settings, and Back returns to the same tab and place:
  engine download and removal, Clear saved data, and the X-Ray, panel style and match score
  buttons.
- Manage servers and Test connection save Settings first, then bring you back to Settings
  when they finish.
- Windows server 18.1 includes engine 27, the same engine as the Docker image. Updating
  from Windows server 17 works again: server 18 stopped when a Kodi device had already
  connected to the server.

## Add-on 1.4.3.1

- Manage servers in Settings opens once and closes cleanly. Its list no longer stays behind the
  start page, and Where faces are checked can be changed afterwards.

## Add-on 1.4.3, Web UI 1.0.2

The Web UI goes back where you came from and switches engines without repeating First Setup.

- Every page has a Back button, and your phone’s or browser’s back gesture returns to the
  page you came from, on the same tab.
- Change a saved server’s TMDb key from External engines with that server’s password. The
  engine this device uses stays as it is.
- Switching to an Internal engine that is already installed and has a TMDb key takes one
  confirmation and returns to the start page. Only a missing step is asked for.
- Linking a server that wakes up slowly no longer times out, and engine update controls
  appear only in the Updates tab.
- Settings and messages call the engine on this device the Internal engine, as First Setup does.

## Add-on 1.4.2, engine 27

Kodi profile backups and system updates work with the Internal engine installed.

- Engine 27 contains only ordinary files and folders. Earlier Linux engines included
  library links that some backup and system update tools refuse, such as a LibreELEC
  update that backs up the Kodi profile first.
- X-Ray removes those links from an installed engine by itself, also with an External
  engine selected, with updates off or without internet. The engine keeps working and
  doesn't need to be downloaded again.

## Add-on 1.4.1, engine 26, Windows server 17

Open the Web UI from the QR code in Kodi. Save, name and switch between External engines without leaving the add-on. On Windows, one Kodi X-Ray Server app replaces the old shortcuts.

- Web UI 1.0.1 uses Kodi’s web login. The address works with or without the final slash.
- Go to Settings → Setup → Manage servers to add a server or switch to one you’ve saved.
  Enter the server password once per Kodi device. You can set the first Docker password here.
- Open Kodi X-Ray Server on Windows to start or stop the server, see each linked device’s
  name, last IP address and activity, reset the password or check for updates.

## Add-on 1.4.0, engine 25, Windows server 16

- Run First Setup once on each Kodi device after updating. Your preferences stay in place.
  New installations start with Face outlines and Show X-Ray Info first enabled.
- Choose an engine, Picture source and shortcut labels with your remote or through the
  Kodi X-Ray Web UI. You can resume an interrupted setup and test the server connection.
- If you use an External engine, update the server and all Kodi devices together.
  A server password and separate device approvals replace the shared access token.
  Open Windows Setup for the first upgrade. Docker accepts the first password on your
  trusted local network for 15 minutes after startup. Restart an unconfigured container
  to open another setup window.
- Save multiple servers and revoke individual devices. You can reset a forgotten server
  password on the server without disconnecting approved devices.

## Add-on 1.3.2, engine 24, Windows server 15

- **Engine 24** can prepare the cast faster when you start a TV episode.
  X-Ray reuses the connection to TMDb while it looks up cast members.
- If the first cast request fails, X-Ray tries again when you press the
  button. The panel can update when the missing cast photos arrive.
- **Screen capture** waits for Kodi to pause before taking a screenshot.
  On Android, the Screen capture helper (1.0.1) frees the image when a
  capture finishes after a timeout.
- The start page checks the Internal engine again if it couldn't confirm
  that the face models were ready.
- Engine 24 keeps saved credits when a refresh fails. Character names
  containing a comma stay together. Older results are checked again once.
- **Windows server 15** includes engine 24. Starting or updating the server
  can continue if Windows couldn't start the PowerShell transcript.

## Add-on 1.3.1, Windows server 14

- **Finish Setup** waits briefly for the Internal engine to start before
  showing the menu again. An old installation warning no longer appears
  over a working panel after the engine starts or you switch engines.
- **Style, Match details and All Cast** reuse controls that can stay in
  place when you switch views. This reduces redrawing on the panel.
- **Windows server 14** keeps the quiet update option when Windows asks
  for administrator approval. The Start menu update still asks before
  installing. The face engine stays at version 23.

## Add-on 1.3.0, engine 23, Windows server 13

- **Screen capture on Android.** On supported Android devices you can leave
  MediaCodec (Surface) on. X-Ray takes a screenshot of the paused video
  without reopening the file or stream. This needs a compatible Kodi 22 build
  on 32-bit or 64-bit ARM with Android 8 or later.
- **Automatic** is the default Picture source for new installs. X-Ray tries
  Screen capture first. If it fails, X-Ray tries Video file. After two failed
  screenshots it remembers Video file for that decoder. Updates keep your choice.
  You can change it in Settings → Playback.
- **Finish Setup** selects the Internal engine when your device can run it.
  You can still use an External engine. Devices that need a server ask for its
  address and access token.
- **Playback and the panel.** Automatic waits for a delayed pause. Back cancels
  a request even while Kodi is checking the paused time. Reopening All Cast
  includes credits that arrived while you were browsing.
- **Engine 23** checks the screenshot before reusing a result at the same time.
  When a face could match a photo that is still loading, X-Ray can check it again
  as the cast fills in. Conflicting cast IDs no longer stop the rest of the
  credits from loading.
- **Windows server 13** includes engine 23. Setup can replace a missing TMDb key
  while keeping the existing server access token.

## Add-on 1.2.2, engine 22, Windows server 12

- **Cards and Faces.** X-Ray shows the first matches while it checks the remaining
  faces. A light sweeps across each face being checked. A brief underline marks
  each new card. You can keep browsing while the guest cast loads.
- **Match details.** Engine 22 can explain an uncertain match with Small region,
  Low similarity or Close candidates. In Settings → Panel, choose Score and labels,
  Score only or Labels only. The Match details button turns your selection on or off.
- **Diagnostics.** Open Settings → Setup → Troubleshooting → Diagnostics to see
  versions, connection status, cache use and analysis times. The start page shows
  the add-on and engine versions. X-Ray learns your External engine version during
  playback, so opening the menu leaves an idle server asleep.
- **Video file.** Different cuts of the same movie could share a saved result at the
  same time. Engine 22 reuses a result only for the same video and position during
  playback. The cast photos stay available across sessions.
- **Windows server.** Server 12 includes engine 22. Setup checks permissions and
  stages the update while the current server keeps running. If the new server fails
  to start, Setup tries to restore the previous version, settings and database.

## Add-on 1.2.1, engine 21, Windows server 11

- **Internal engine.** The progress bar follows the download, verification, unpacking and
  installation. It reaches 100% once the engine is in place. There is no Cancel button to
  mistake for OK. The previous engine stays in place if the download fails validation.
- **Video file.** Two pauses a fraction of a second apart could show the same saved result.
  The engine now checks the exact time before reusing a result and rejects a frame if it
  cannot confirm that the frame covers the pause time.
- **First press.** If the guest cast arrives after the first face matches, X-Ray can finish
  matching the same picture without another press. Choose Show Now to see the results so far.
- **Playback.** A press can share work already underway to open the video. Stopping a video
  or switching episodes discards late results. A cache size check no longer wakes an idle
  home server on its own.
- **Cast photos.** If a title leaves the cache while photos are being collected, a late
  result can no longer overwrite a new job. The Windows server includes engine 21.

## Add-on 1.2.0, engine 20, Windows server 10

- **No RAM while nothing plays, on every engine.** The internal engine (LibreELEC, Linux and Windows
  PCs) now runs only while it is needed: it starts when a video starts and stops 90 seconds after
  the last one ends. Before, it stayed in memory as long as Kodi ran (about 170 MB on LibreELEC
  with nothing playing). At Kodi start it runs once to check its face models, then stops 90 s later.
  The home servers (Docker on Linux, the Windows server, a systemd install) do the same: while
  nothing is asked only a small listener (about 30 MB) holds the port, and the engine starts at the
  first request (under a second on a PC) and stops 2 minutes after the last one. A playing video
  keeps it awake.
- **The first X-Ray of a video is much faster with Video file.** The engine now opens the video
  about 10 seconds after it starts and keeps it open while it plays, so the first press only winds
  to the paused frame. On LibreELEC with a 4K web stream, the first press now takes about 4 s,
  down from 7.5–8.5 s, the same as the presses after it.
- **Less RAM while it works.** The engine loads its face models once instead of twice, and reads one
  video frame at a time on a Kodi device (two at a time on a server). On LibreELEC the engine
  starts at about 126 MB (was 173 MB); with Screen capture it peaks at about 385 MB (was 430 MB).
  With Video file the engine keeps the video open while it plays, about 630 MB, and frees it all
  when the video stops.
- **One container for Docker.** The gallery worker now runs inside the engine, so the Docker
  install is a single `xray-api` container (memory limit 1 GB). An old `xray-worker` container
  only waits and says to remove it: delete the `xray-worker` service from your compose file. A
  systemd install needs only `xray-api.service`.
- **Fixes from a full code review:**
  - After a read error in the middle of a video, the engine reported an error instead of reading
    an earlier frame as the paused one.
  - The panel no longer stays on "Loading" when Kodi can't say what is playing; it says so.
  - A video that stopped before its read-ahead is never shared again; the video file server runs
    only while a video plays, and parts of the video already in memory are served without opening
    the file again.
  - The internal engine is never started on a port another program uses; X-Ray says which setting
    to change.
  - On Windows an automatic engine update waits until nothing plays before it swaps the engine.
  - Cast photos that failed once and will be tried again count as still coming, so an answer is not
    saved before they are ready; a photo download in progress is never queued twice.
  - The cache size answer from the engine never overwrites a size you changed meanwhile; the
    smallest cache on this device is now 20 MB (the engine needs 10 MB, plus the photos).
  - Kodi started while a video already plays prepares it like any playback.
  - `.strm` files are read only at their start.

## Add-on 1.1.0, engine 19, Windows server 9

- **Picture source: Video file is about three times faster.** A 4K frame from a stream that plays
  from a web link now takes about 5–8 s from the key to the cards, down from about 17 s. On
  Android with MediaCodec (Surface) on, where Screen can't capture the
  picture, X-Ray is now quick enough for everyday use.
- **The same frame as before.** The engine still reads the exact frame Kodi is paused on, never a
  nearby keyframe: it now jumps straight to the keyframe before it and decodes only what that frame
  needs (engine 19, with PyAV). Frames nothing else refers to are skipped until a quarter second
  before the position; the frame read is identical, byte for byte, to a full decode.
- **Kodi keeps what the engine asked for.** The add-on keeps the parts of the playing video the
  engine reads for every frame (its header and index) in memory, up to 32 MB, and keeps up to three
  connections open, so a stream from a web link no longer opens a new connection for each of them.
  Ten seconds after a video starts it reads the start and the end of the file ahead.
- **A smaller engine.** The stock OpenCV and PyAV packages each carry a full copy of FFmpeg. We
  rebuilt OpenCV without its video reader or FFmpeg and rebuilt PyAV with an FFmpeg that only
  decodes.
  The download for LibreELEC and Linux PCs is about 111 MB (was 134 MB) and takes about 227 MB
  installed; the Windows one is about 99 MB (was 104 MB). Faces and frames are exactly the same as
  before.
- **Clearer names.** *Where faces are checked* now offers **Internal engine (this device)** and
  **External engine (your home server)**, and the picture source **Screen** is now **Screen capture**,
  the same words as in the README and the guides.
- **Crew tiles no longer turn grey** under "No one recognised": the panel opened in Faces and switched
  to Cards when nobody matched, and the Cards backdrop was drawn over the crew.
- Works with older engines and servers too, only slower (Video file needs engine 13 or later).

## Add-on 1.0.8

- **Faces never gives up.** The Faces style takes up to eight people and no longer switches to
  Cards with "Faces style doesn't fit this frame" when faces are close together. Each card stands
  near its own face, never beside someone else's, and a thin line joins it to its face, a short
  one when it sits right beside it. Lines run straight or with a bend and never cross a face, a
  card or another line. The cards are the same as before.
- **A whole focus frame.** Cards stand 16 px off the face box, so the focus frame shows on all
  four sides instead of stopping where the card met the box.
- **No room on the picture.** When a face fills the picture, or a small face in a crowd has no
  place that reads as its own, its card goes to the left end of the panel, still joined to the
  face by its line; the crew then shows fewer tiles a page.

## Add-on 1.0.7.6

- **The panel goes to the top again when a face is low.** Since the loading panel (1.0.7) the
  answer always stayed at the bottom, even over half a face. It now moves to the top when the
  bottom would hide a quarter or more of a face and the top covers fewer faces.
- **F2 puts the panel in its best place.** Changing the style now moves the panel to the top or
  the bottom, whichever covers fewer faces, as the documentation said.

## Add-on 1.0.7.5

- **The crew stays readable under the focus.** Moving onto a director or writer covered their
  tile with a plain grey box: their photo and name were drawn under the focus colour. They are on
  top of it again, as on the cast cards.

## Add-on 1.0.7.4, engine 18, Windows server 8

- **No more "Possible" person who isn't there.** Since 1.0.7, with Picture source Screen, X-Ray's
  panel opened before the picture was taken, and on LibreELEC the picture holds Kodi's own screen:
  the director's or writer's photo in the panel was found as a face. It showed up as a Possible
  cast member with no frame around anyone, always at the same place, and the Faces style said the
  frame did not fit. The picture is now taken first and the panel opens right after (at once
  when the video is already paused, about 0.2 seconds later when it was playing).
- **Saved answers start fresh, once.** Answers saved from 1.0.7 to 1.0.7.3 can hold such a
  photo. After this update the face engine on your device forgets its saved answers once (cast
  photos and face data stay); engine 18, the Docker image and Windows server 8 do the same for a
  server. The first X-Ray at a moment you looked at before takes a little longer once.

## Add-on 1.0.7.3, engine 17, Windows server 7

A full code review of 1.0.7.2. Fixes, most of them in rare situations:

- **The cache size reaches a new engine at once.** When engine 15 said it had no cache setting,
  the engine 16 that replaced it was asked only an hour later.
- **Clear saved data and Remove face engine are always done by X-Ray's service**, which stops
  the engine first. When the service was busy, the menu deleted the files itself, while the
  engine still had its database open. You now hear when something could not be deleted, and
  nothing is reported as done when it was not.
- **Switching Picture source analyses the picture again.** A screenshot and the video file at
  the same moment shared one saved result, so Video file showed the screenshot's faces.
- **A failed seek is an error, not the wrong picture.** When the video file could not be wound
  to the paused moment, the film's first frame could be analysed and saved for that moment.
- **Cast photos that can never arrive are not waited for.** A cast member whose photos failed
  four times kept X-Ray waiting for them, and a photo download cut short by an engine restart
  stayed unfinished.
- **Your NAS passwords stay in Kodi.** Kodi's own cast thumbnails can be network paths with a
  user and password, or signed links; only plain public HTTPS photos go to the engine now, and
  the engine deletes such addresses it saved before.
- **Ready means ready.** The start page said Ready when the engine answered but had no face
  models; it now says what is missing.
- Two Kodi devices pressing X-Ray at the same time can no longer mix up the face detector.
  Cast photo downloads check every redirect before following it, stop at 10 MB, and are kept
  small in memory. Actors without a character name are recognised and listed.
- Settings saved from the start page or the key dialogs no longer undo a setting X-Ray changed
  meanwhile. Downloading the face engine from Settings while the automatic update runs no
  longer breaks either one. The video file server drops connections that stop answering.
  X-Ray asks Kodi much less often what is playing, and lets go of the paused picture when
  playback goes on.
- Windows server 7: setup always sets the data folder's permissions and stops if another
  account could change anything in it; the keys file is replaced safely during an update.
- Container scripts install the firewall unit they enable and stop at the first failed step.

## Add-on 1.0.7.2

- The cache size reaches the face engine after an engine update too. 1.0.7.1 asked the engine
  once when it started; when that was still engine 15 (no cache setting), the engine 16 that
  replaced it was never asked, so the limit only applied after Kodi restarted. Now a restarted
  engine is asked again, and an older server is asked again every hour.

## Add-on 1.0.7.1, engine 16, Windows server 6

- **Cache size in MB.** *Settings → Setup → Storage* has one cache setting, in MB, 100 by
  default, from 10 to 200 (cast photos are small: about 200 films' casts fit in 100 MB):
  *Cache size on this device* when the engine runs on this device,
  *Cache size on the server* when it runs on a server. It replaces *Maximum cached actor
  photos*, which counted photos. When the cache is full, the titles opened longest ago go
  first, with their photos and face data; the one on screen stays. It can never be more than
  the free space: the engine says what it set, and the setting shows that. A server's limit is
  shared by every Kodi device that uses it, and each one shows the server's value when it
  starts.
- **Clearing never piles up.** One clean-up at a time, at most every 10 seconds, by the
  engine's photo worker (never while it answers X-Ray), with a short pause per title. Over the
  limit it clears down to 90 % of it, so a new photo doesn't start another clean-up.
- **Downloading the face engine stays in front.** Started from Settings opened on the start
  page, its progress went behind the start page's list. The list now comes back only after the
  download, and the dialog says what changed: *Face engine updated: engine-v15 → engine-v16*.
- Engine 16 (also the Docker image and Windows server 6): `GET`/`PUT /api/v1/cache`. Without a
  limit from Kodi, `cache.max_bytes` in the configuration applies, now 100 MB by default.

## Add-on 1.0.7, engine 15, Windows server 5

- **The panel opens the moment you press X-Ray.** Instead of a Kodi notice and a wait,
  X-Ray's own panel appears at the bottom of the screen at once, with the director and
  writers already on the right (the engine now sends them when the video starts). Its
  status line and one bar follow the engine's real steps: *Capturing picture…*,
  *Finding faces…*, *Matching faces · 2 of 3*. When the cast photos of a new title are
  still coming, the same bar shows two steps: *1/2 Getting cast photos · 6 of 9*, then
  *2/2 Matching faces*. OK shows what's ready so far, Back cancels, F4 or blue plays on.
- **The answer grows into the same panel.** The cards, buttons and page arrows are added
  to what is already on screen: nothing is drawn again and nothing jumps, at 23.976, 24
  and 25 Hz too. The bar moves once a frame and never redraws. The panel stays at the
  bottom where it opened; after F2 it moves to the top when that covers fewer faces.
- **No more Kodi notices.** Problems after the X-Ray key are written in the panel, in
  amber, with what to do on the line below (Android's *MediaCodec (Surface)* advice
  included); it closes by itself after about 4 seconds, 10 with advice. Messages from
  while nothing was on screen (server unreachable at the start of a video, engine
  stopped, no engine for this device) are shown on a band above the panel at the next
  press. Settings, key choices and the start page no longer pop up a confirmation: they
  show the change themselves. The *Progress messages* setting is gone.
- When X-Ray is pressed right after a new title starts, before the engine has sent the crew,
  the crew goes into the open panel while it still loads, not with the answer.
- Long hyphenated names break after the hyphen (*Horder-* / *Payton*), never inside a word.
- **Four actors and three crew in one row.** The panel's side margins are narrower, so a
  fourth cast card fits at full size; the crew shows three at a time. More of either pages
  with Left/Right and the arrows, as before. The engine now sends every director and writer
  (it stopped at eight), since the crew has pages.
- **The focus moves in one frame.** Every card, button and tile has its own focus outline,
  drawn with the panel and shown only while it has the focus, so moving between actors, onto
  the crew or between pages changes in a single frame: no outline sliding or resizing on the
  way. Turning back a page lands straight on its last card.
- **Check for Updates and See Changelog** on the start page shows this changelog: the
  one that came with the add-on when it is up to date, or what changed in the newer
  version (from GitHub) before Kodi installs it. The add-on now carries this file as
  `changelog.txt`.
- **Settings in three tabs**: *Setup*, *Playback* and *Panel*, with *Picture source* first
  under Playback. Stored values are kept.
- **Picture source: Video file is faster on large files.** The add-on keeps one Kodi file
  handle open while the engine reads the paused frame, instead of opening the video
  again for every read. Measured on a LibreELEC box with a 4K film on a NAS hard disk over
  SMB: 8.0 seconds from the X-Ray key to the answer instead of 10.2 (from an SSD the
  difference is small).
- **Cast photos come in faster** (engine 15): the engine fetches the photos of four people at
  once instead of one after the other. The face work on them still runs one at a time and rests
  as long as it worked, so a small Kodi box or a busy server gets no more load than before:
  on our test server 41 people took 24 seconds instead of 31, at the same peak of one core.
  TMDb was never the slow part (0.07 s a request).
- Engine 15 (also the Docker image and Windows server 5): `/api/v1/xray/progress/{id}`
  reports the step of a running X-Ray request, `/api/v1/media/{key}/gallery` the cast
  photo count, and `session/start` answers the crew and the cast list's scope.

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
