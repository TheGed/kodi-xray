# API v1

Base URL: `http://<backend>:8787/api/v1`. All functional endpoints require
`Authorization: Bearer <token>`. Authorization values are never logged.

`GET /health` reports process and dependency status. `GET /ready` checks the
database, models and any configured media roots. It also requires ffmpeg and
ffprobe when legacy file mode is configured with path maps. It returns 200
when the required checks pass and 503 if any fail.

`POST /api/v1/session/start` accepts client/Kodi/platform data plus the media
payload. It returns HTTP 202 after storing media/cast and queueing missing
gallery work without waiting for embeddings. The response includes these fields.

- `media_key`, the registered title's key.
- `gallery_ready`, the number of cast members with reference embeddings.
- `gallery_queued`, the number of cast photo jobs queued or running.
- `crew` and `cast_scope`. Engine 15 returns these at session start, so the
  add-on can show crew and choose the cast label before recognition finishes.
  The scope can be `film`, `episode` or `show`, or null if unavailable.

This example uses the legacy mapped-file endpoint, `POST /api/v1/xray`.

```json
{
  "client_id": "living-room",
  "media": {
    "file": "nfs://10.42.42.3/mnt/bigdata/downloads/Movie.mkv",
    "media_type": "movie",
    "title": "Movie",
    "year": 2026,
    "unique_ids": {"tmdb": "123"},
    "cast": []
  },
  "playback": {"position": 4123.27}
}
```

`POST /api/v1/xray/frame` is the Screen endpoint. Send `client_id`, `media`
without `file`, `playback.position`, and the base64 frame in `image`. Set
`pixel_format` to `encoded` for JPEG or PNG (the default), or to `bgra` for a
raw BGRA buffer with `width` and `height`. The optional `color` is `sdr` (the
default), `hdr` or `dv_tunnel`.

The recognition response contains `media_key`, timestamp, inference-frame
dimensions, people with normalized boxes, similarity and top-two margin,
`unknown_faces`, cache state and latency. Screen and Video file can include
**Possible** matches in `people` with `accepted: false`. Unknown faces are
counted separately. Screen and Video file results also include a `crew` list
with each credit's `name`, `job` (`Director` or `Writer`), optional `id` and
optional `image`. Engine 15 returns the available director and writer credits
with a safety cap of 40 TMDb entries.

Episode media may also include `show_unique_ids` with the parent series'
`tmdb`, `tvdb`, `imdb`, or `tvmaze` IDs. Keep episode IDs in `unique_ids`:
they must not be used as show IDs. The client supplies the series premiere
year rather than a later season's release year. TVmaze resolves explicit show
IDs first; title search validates the year and alternative titles, including
Trapped / Ófærð. Older clients without `show_unique_ids` retain title lookup.

`POST /api/v1/xray/video` (engine 13 and later; `GET /health` reports
`"video_file": true`) is the add-on's *Picture source: Video file*. It takes the
same body as `/api/v1/xray` without `media.file`, plus `video_url` and `color`
(`sdr`, `hdr` or `dv_tunnel`):

```json
{
  "client_id": "living-room",
  "media": {"media_type": "movie", "unique_ids": {"tmdb": "123"}},
  "playback": {"position": 4123.27},
  "video_url": "http://192.168.1.200:40123/<random>/video",
  "color": "sdr"
}
```

`video_url` is the add-on's own file server, which serves only the video
playing, through Kodi. It must be plain `http` to an IP address on the home
network, this machine or a VPN range (100.64.0.0/10, as Tailscale uses), with
no user, query or fragment; anything else is a 422. The engine opens it once
per request, seeks with Range requests, decodes one frame and closes it. The
1.0.7 add-on reuses an open Kodi file handle across those reads where possible.
A cache hit avoids reading the frame again.
A video that can't be opened or read at that position is a 502.

`GET /api/v1/people/{id}/portrait` returns a cached portrait for themes that
use one. `GET /api/v1/metrics` returns counters and DB/cache sizes.

Engine 15 adds two lookups.

- `GET /api/v1/xray/progress/{id}` takes the `progress_id` sent with a Screen capture or
  Video file recognition request. It returns the current `step`, progress
  bounds (`fraction` and `next`), and `faces_done` and `faces_total`. An unknown
  progress ID returns 404.
- `GET /api/v1/media/{key}/gallery` takes the title's `media_key` and returns
  `gallery_ready` and `gallery_queued` without running recognition. An unknown
  media key returns 404.
- `GET /api/v1/cache` (engine 16) returns `limit_mb`, `used_mb`, `free_mb` and
  `max_mb` (the most the limit can be: the cache and the free space together,
  less a 300 MB reserve). `PUT /api/v1/cache` with `{"limit_mb": N}` (at least
  10) stores a new limit, at most `max_mb`, and answers the same fields. The
  gallery worker clears the oldest titles down to 90 % of the limit within about
  10 seconds, one clean-up at a time; the API never clears for the limit.
  Without a stored limit, `cache.max_bytes` from the configuration applies
  (100 MB by default).

