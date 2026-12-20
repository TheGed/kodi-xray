# Recognition

The backend depends on the `FaceRecognitionBackend` contract (`detect`,
`align`, `embed`) rather than a model-specific API.

The baseline uses:

- OpenCV YuNet `2023mar`, SHA-256
  `8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4`, MIT;
- OpenCV SFace `2021dec`, SHA-256
  `0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79`,
  Apache-2.0.

`install-models.sh` downloads exact files from the official OpenCV Hugging
Face organization, verifies both hashes, and writes a local manifest including
source, version, license and download date. Weights are not committed.

YuNet supplies a box, five landmarks and detector confidence. SFace performs
landmark alignment before returning an L2-normalized embedding. Gallery images
are rejected when the face is small, blurred, absent, or ambiguous among
multiple similarly-sized faces.

Screen and Video file match one paused frame. Each identity is scored by its
best validated reference image. Acceptance requires a minimum cosine score
and a margin over the runner-up. For episodes, eligible cast members from
elsewhere in the series can qualify as confident matches in recaps and
flashbacks. Candidates that fall short of acceptance can appear as **Possible**
if they meet the engine's rules. Cast members credited only elsewhere in the
series appear only as confident matches.

In legacy mapped NFS mode, neighbouring frames at ±0.5 seconds may reinforce
a match. The central frame defines the face boxes. The upstream Proxmox
configuration uses a `0.36` match threshold, a `0.10` margin and a `0.45` YuNet
detector threshold.

InsightFace remains a possible future backend, but its public pretrained model
packs are restricted to non-commercial research. They are not downloaded or
accepted by this deployment.

Metadata lookup uses film and parent series IDs when available. For an episode,
TMDb uses the series ID and season and episode numbers to request the episode's
credits. The providers can look up a series by title when needed. If the legacy
mapped-file request supplies a filename such as `Show (Year) - S01E02...`, the
backend can infer the show, year, season and episode from it.

The engine can supplement TMDb credits with TVmaze and Kodi cast data. TVmaze
can provide the show's main cast and episode guests. Its data is used under the
[TVmaze CC BY-SA terms](https://www.tvmaze.com/api).

Engine 30 adds photos of characters as they appear in the movie or show. It gets
movie photos from TheTVDB and TV show photos from TVmaze. Each character photo
is used only for that movie or show and never becomes a general reference photo
for the actor. The engine compares the actors' own photos first. A character
photo can produce only a sure match, never a "Possible" match. The engine asks
TheTVDB only about the movie you're playing, using its IMDb or TMDb ID. It
caches the response on your own device or server. Metadata provided by
[TheTVDB](https://thetvdb.com/).

Engine 15 fetches reference photos for up to four people at once. The gallery
worker processes faces one at a time and rests between pieces of face work.
