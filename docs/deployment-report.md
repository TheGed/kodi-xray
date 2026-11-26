# Deployment report

Status at 2026-09-07: backend and Kodi client deployed and live-tested on the
Fire TV client at `192.168.1.148`.

## Installed topology

- Proxmox VE `8.4.16`; no reboot, routing, NAS, export, or existing-guest
  changes were made.
- New unprivileged LXC `113`, hostname `xray-backend`, static
  `10.42.42.6/24`, on-boot startup order 4.
- 6 vCPU visible with `cpulimit=4`, 8 GiB RAM, 2 GiB swap, and 32 GiB root on
  `nvme1-lvm`.
- Host `/mnt/bigdata/downloads` is bind-mounted at `/media` with `ro=1`; no
  duplicate NFS mount or host `/etc/fstab` entry was created.
- API `http://10.42.42.6:8787/api/v1`; nftables default-deny allows 8787 only
  from `10.42.42.0/24`, `10.21.21.0/24`, and `192.168.1.0/24`.
- Backend/addon/API/adapter versions: `0.1.1` / `0.1.10` / v1 / v1.
- `xray-api`, `xray-worker`, and boot-ordered `xray-firewall` are enabled and
  active as tested. API and worker run as locked user `xray` with no new
  privileges and empty capability sets.

Host configuration snapshots are under
`/var/lib/vz/xray-backups/20260907T183502Z/`. They are inventory/rollback
evidence; the snapshotted host files were not edited.

## Models and reference skin

- OpenCV YuNet `2023mar`, SHA-256
  `8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4`.
- OpenCV SFace `2021dec`, SHA-256
  `0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79`.
- CPU inference baseline; iGPU passthrough was deliberately not added.
- Pellucid reference commit
  `1394c02fc8b189263ae6abf1b1102b2a4d7bc7f1`. The Fire TV installation
  registers the `xrayActor` and `xrayCharacter` fonts in every Pellucid Remix
  fontset and loads the matching X-Ray theme override.

## Verification evidence

- Local automated suite: 37 tests passed; Python bytecode compilation, shell
  syntax, XML parsing, ZIP integrity, and secret scan passed.
- `/ready`: HTTP 200 from both inside the CT and routed client LAN.
- Missing bearer token: HTTP 401. Parent traversal attempt: HTTP 422.
- `xrayctl doctor`: media readable/not writable, DB, models, ffmpeg/ffprobe,
  free space, and disabled background indexing all passed.
- Real SDR scene, *The Judge* at 1200 s: Robert Downey Jr. accepted at cosine
  `0.8247`, top-two margin `0.6392`; cold latency `709.25 ms`.
- Same scene cache hit: `79.86 ms`.
- Four additional SDR samples accepted at cosine `0.5419`–`0.8247`; one
  uncertain scene remained Unknown rather than being force-labelled.
- Real DV/HDR unrelated scene tested against the two *The Judge* actors:
  `people=[]`, `unknown_faces=1`, cold latency `2727.48 ms`.
- Gallery jobs: 2/2 done on first retry-free run, two embeddings stored.
  Accepted detections persist in SQLite and temporary `/run/xray` frames are
  removed after analysis.
- Host load after the test burst was approximately `1.01 / 1.20 / 1.16`.

## Client handoff and known limits

The installable package is `dist/script.kodi.xray-0.1.10.zip` (SHA-256
`47c58f529554061bef03daedf776f6a77439e0920b03ff1eea066514c5952f21`).
The reproducible deployment source bundle is `dist/kodi-xray-0.1.1.tar.gz`;
regenerate it with `infra/packaging/build-source.sh`. In each Kodi
client, install from ZIP, keep backend URL `http://10.42.42.6:8787`, copy the
token from `/etc/xray/xray.env`, and verify the exact NFS URL prefix used by
that client. The current allow-listed mappings cover the documented IP/host
forms; a different Kodi source prefix must be added explicitly.

Pellucid Remix rendering was live-tested on the Fire TV client. Character
names use the 32 px white primary style; actor names use the 20 px pink
secondary style. Card width uses the active Pellucid TrueType advance metrics
for the longer rendered line, within a 120–520 px range; card height is 72 px.
Inline face connectors are hidden.
The 32:20 hierarchy retains the same 1.6 ratio as Pellucid's 48:30 pause title
and filename. HDR cold analysis
is slower than SDR on the CPU baseline (about 2.7 s in the tested 4K DV/HDR
sample); cache hits remain fast.

## Adaptive-frame optimization (2026-10-25)

Backend `0.1.1` decodes and analyzes the paused frame first. It returns
immediately when no face is present or when every detected face clears the
stricter fast-path similarity and margin thresholds. Ambiguous frames retain
the original two-neighbor temporal analysis. Media probe results are cached by
path, size, and modification time.

The same six HLG episode timestamps were measured cold before and after the
change. Recognized names and unknown results remained unchanged:

| Timestamp | 0.1.0 | 0.1.1 |
| ---: | ---: | ---: |
| 196.795 s (ambiguous fallback) | 2602 ms | 2490 ms |
| 300 s | 3569 ms | 554 ms |
| 600 s | 2397 ms | 721 ms |
| 900 s (no face) | 2771 ms | 833 ms |
| 1200 s (no face) | 3340 ms | 1002 ms |
| 1800 s | 4285 ms | 1282 ms |

The mean backend latency fell from 3161 ms to 1147 ms (64%). An exact cache
hit measured 1 ms in the backend and 20 ms round-trip inside the container.

## Series identification fix (2026-11-23)

Backend `0.1.2` and client `0.1.11` fix Trapped / Ófærð resolution. The
client sends the parent show's IDs separately from the episode's IDs and uses
the series premiere year. TVmaze uses explicit series IDs first, following
lookup redirects. Title fallback evaluates the year across all search results
and validates alternative titles before selecting a differently named show.
TMDb uses the show ID for episode credits, never the episode ID.

The automated suite passes 45 tests. On CoreELEC the payload now contains
show IDs `tvdb=300754`, `tmdb=64852` separately from episode `tmdb=1151773`.
The provider resolves TVmaze show `10363` (Ófærð, 2015), replacing the incorrect
selection of `9940` (Trapped, 2008). The live gallery contains 59 cast members
including episode guests; 30 have reference embeddings. TMDb remains disabled
until an operator configures its token.

Retested timestamps in S01E01 that previously returned no identified people:

| Timestamp | Result after fix | Similarity |
| ---: | --- | ---: |
| 188.680 s | 2 unknown faces | — |
| 734.431 s | Ingvar Eggert Sigurðsson / Ásgeir | 0.6695 |
| 1048.847 s | Ólafur Darri Ólafsson / Andri Olafsson | 0.5825 |
| 1097.139 s | 1 unknown face | — |
| 1106.288 s | Ingvar Eggert Sigurðsson / Ásgeir | 0.5515 |
| 1109.741 s | Ólafur Darri Ólafsson / Andri Olafsson | 0.6605 |

Each recognized sample also contains one unknown face. Cold backend latency
was 0.82–1.45 seconds. Playback was not stopped; only the X-Ray service was
reloaded. Code/config archives and an online SQLite backup (integrity check
`ok`) are under `/var/lib/vz/xray-backups/20261123-trapped-fix/` on Proxmox.
The client backup is `/storage/backup/kodi-xray-before-trapped-fix-20261123.tar.gz`.

## TMDb portrait enrichment (2026-11-26)

Backend `0.1.3` enables TMDb episode credits and supplements them with the
existing TVmaze/Kodi cast. Series-wide credits supply photos only for people
already present in that cast. Verified TMDb name aliases reconcile differences
such as Ingvar E. / Ingvar Eggert Sigurðsson. Provider IDs map to the existing
person record, preserving reference embeddings and preventing duplicate
identities from competing in recognition.

Additional portrait downloads run in the gallery worker rather than blocking
session startup. Credentials remain in the service environment and are excluded
from source packages and Git. All 50 automated tests pass.

Live Trapped S02E01 validation: 51 cast members remain; usable reference coverage
increased from 22 to 28 people, and reference embeddings from 30 to 64. All 28
gallery jobs completed. The deployed similarity threshold remains `0.42` and
the margin `0.10`.

| Timestamp | Before | After | Similarity |
| ---: | --- | --- | ---: |
| 378.326 s | unknown | Aron Már Ólafsson / Víkingur | 0.6763 |
| 428.569 s | Ebo + unknown | Ebo + Víkingur | 0.6326 / 0.4772 |
| 538.311 s | Agnes + 2 unknown | unchanged | 0.5084 |
| 613.474 s | unknown | unchanged | — |
| 640.032 s | 5 unknown | unchanged | — |
| 642.388 s | unknown | Stormur Jón Kormákur Baltasarsson / Aron | 0.6308 |

These are recognition outputs, not a manually labeled accuracy benchmark.
Uncached backend latency for these samples was 244–941 ms. Playback was not
interrupted. Before deployment, code/config and a consistent SQLite database
backup were saved under `/root/xray-before-tmdb-20261126/` in CT 113 and copied
to `/var/lib/vz/xray-backups/20261126-tmdb/` on Proxmox. SQLite integrity check
returned `ok`.

## Rollback

Application-only rollback keeps the CT and all media intact:

```bash
infra/uninstall/uninstall.sh
```

Destroying only the dedicated CT is separately guarded:

```bash
XRAY_CONFIRM_DESTROY=113 infra/uninstall/uninstall.sh --destroy-container
```
