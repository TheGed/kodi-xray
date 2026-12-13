# Architecture

With **Screen capture**, Kodi captures the paused picture and sends it to the engine.
With **Video file**, Kodi serves the playing file at a private address so the
engine can read the paused frame. The engine detects and matches faces in one
frame and returns normalized boxes. The add-on shows the results in the same
**Cards** or **Faces** panel that opened when X-Ray was pressed.

Engine 15 returns the crew and cast scope at session start. The add-on uses
separate lookups for recognition progress and cast photo counts. See the
[API reference](api.md).

The API and gallery worker run as separate services under systemd and in
separate containers under Docker. The downloaded engine runs them together.
They share a SQLite database in WAL mode. The systemd worker runs at low
CPU and I/O priority. Background whole-library indexing is disabled by default.
Engine 15 fetches photos for up to four people at once.
The gallery worker processes faces one at a time and rests after each piece
of face processing.

Screen and Video file handle the paused frame in memory by default. The
upstream mapped NFS deployment resolves configured file paths and may use
neighbouring frames to reinforce a match. Its original skin adapter provides
the visibility, safe-area and theme settings for that layout. Under the
upstream Proxmox setup, the LXC sees its media through a read-only bind at
`/media`. The mapped-file analyser writes temporary frames under
`/run/xray/analysis-*` and removes them after analysis by default.

