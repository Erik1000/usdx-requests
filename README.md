# USDX Requests

A standalone FastAPI companion for UltraStar Deluxe and USDB Syncer. It searches
the Syncer catalog, starts downloads, saves song requests and displays USDX's
current singing status. Downloaded requests are mirrored to a USDX playlist
named `queue` when the shared song and playlist directories are configured.

**Current limitation:** the queue does not yet automatically play songs; lyrics
and vocals preferences are saved but are not applied by USDX.

## Run locally

Python 3.10 or later is required. From this directory:

```sh
python -m venv .venv
```

Activate `.venv` for your platform, then:

```sh
python -m pip install .
python -m usdx_requests
```

Open <http://127.0.0.1:8000>. The installed `usdx-requests` command is also
available; both commands accept `--host` and `--port` for the HTTP server.
Only run one process: each process owns the status listener and queue worker.

Configure the USDB Syncer collection, credentials, song folder and download
options, then start its API with nonlocal search and downloads enabled:

```sh
usdb_syncer serve --host 127.0.0.1 --port 8080 --show-nonlocal --allow-downloading
```

Start a USDX build containing the optional status bridge with
`USDX_STATUS_PORT=8766` in its environment. Start the companion before the
game, or wait for the game's automatic reconnect.

## Configuration

| Environment variable | Default | Purpose |
| --- | --- | --- |
| `USDB_SYNCER_URL` | `http://127.0.0.1:8080` | Syncer API origin |
| `USDX_STATUS_HOST` | `127.0.0.1` | Address on which the status listener binds |
| `USDX_STATUS_PORT` | `8766` | Status listener port; must match the game |
| `USDX_QUEUE_DB` | `usdx-queue.sqlite3` | SQLite database path, relative to the working directory unless absolute |
| `USDX_SONG_ROOT` | `game/songs` | Directory containing Syncer's downloaded songs and `.usdb` metadata, as seen by this service |
| `USDX_PLAYLIST_DIR` | unset | USDX's actual playlist directory, as seen by this service; required to export the queue |
| `USDX_GAME_SONG_ROOT` | unset | Base path written into `queue.upl` for USDX, when the game sees songs at a different path than this service |
| `USDX_ADMIN_PASSWORD` | unset | Password for the `/admin` request log and CSV export; configure it before enabling admin access |

## USDX queue playlist

Set `USDX_SONG_ROOT` to Syncer's configured download directory, and
`USDX_GAME_SONG_ROOT` to the corresponding base directory as seen by USDX when
it differs. Set `USDX_PLAYLIST_DIR` to the playlist directory used by USDX.
For portable Windows
builds the latter is normally `playlists` next to the game executable; for an
installed Windows build it can be `%APPDATA%\ultrastardx\playlists`, and for
Linux it is typically `~/.ultrastardx/playlists`. The directory must exist and
be writable by the service. Start or restart the service after setting them.

Requests are persisted in SQLite immediately. When USDX reports that a queued
song has started playing, the oldest matching request is removed automatically.
Search result pages are also recorded, and each request stores a complete
snapshot of the Syncer song data so the request history remains useful even if
the song later disappears from USDB or Syncer.
Played and cancelled requests remain in the database for recovery and admin
reporting, while the active queue only shows pending requests.
The service only marks a request ready when both its lyrics/TXT file and audio
file exist locally. Syncer's `Synchronized` status alone is not sufficient,
because Syncer can retain that status after a failed resource download. The
service locates the TXT file from Syncer's
`.usdb` metadata and mirrors it to `queue.upl` in request order. Each entry
includes its exact song path, which this USDX build uses to distinguish songs
with the same artist and title. The UI shows whether an entry is in the file or
still waiting; file and configuration errors are shown in the queue panel.
Local song availability is indexed once at startup, so song searches do not
scan the song directory.
Playlist export is retried automatically after temporary errors.
Searches and download attempts are recorded in SQLite, including the complete
song data returned by Syncer. Queue requests are accepted only while USDX is
connected; searching and downloading remain available while it is offline.

Select **Load playlist → queue** in USDX to see updates. The updated USDX build
discovers the playlist even if it is created after startup. USDX indexes songs
at startup, so restart USDX after downloading songs it has not indexed yet;
its configured song directories must include the same songs. Multiple requests
for the same song remain separate in the web queue and playlist file, but
USDX's song selection shows each song only once.

The service owns `queue.upl`: manage requests through the web interface.
It refuses to overwrite an existing `queue.upl` without its database's ownership marker;
rename an unrelated playlist before enabling export. If the file is modified
in USDX and loses that marker, export stops and the UI reports the conflict.
Other playlists are untouched. Requester names and preferences stay in SQLite.

## Admin request log

Set `USDX_ADMIN_PASSWORD` and open `/admin` to review all requests, including
the latest USDB Syncer status and whether both audio and lyrics are present.
The page uses HTTP Basic authentication and provides a CSV download.

## Docker

Build the image from this project's root:

```sh
docker build -t usdx-requests .
```

For Docker Desktop, with Syncer and USDX on the host:

```sh
docker run --name usdx-requests --restart unless-stopped \
  -p 127.0.0.1:8000:8000 -p 127.0.0.1:8766:8766 \
  -e USDB_SYNCER_URL=http://host.docker.internal:8080 \
  -e USDX_SONG_ROOT=/songs -e USDX_GAME_SONG_ROOT=/absolute/game/song/path \
  -e USDX_ADMIN_PASSWORD=change-me \
  -e USDX_PLAYLIST_DIR=/playlists \
  -v /absolute/host/song/path:/songs:ro \
  -v /absolute/host/playlist/path:/playlists \
  -v usdx-requests-data:/data \
  usdx-requests
```

On Linux, add `--add-host host.docker.internal:host-gateway` if the hostname is
not provided by Docker. Syncer must listen on an address reachable from the
container; its loopback-only listener may not be reachable via the host gateway.
Configure Syncer's host accordingly on a trusted network. The Docker image binds
its status listener to all container interfaces; the example publishes it only
on host loopback. Keep the port mapping and `USDX_STATUS_PORT` aligned if either
is changed. The named volume preserves the SQLite database across containers.
Bind-mounting `/data` requires it to be writable by container UID 10001.
Replace the example bind mounts with actual host directories. On Windows,
`USDX_GAME_SONG_ROOT` should be the Windows path USDX uses for the mounted song
directory (for example `C:\Karaoke\Songs`); the service uses the container path
`/songs` to read metadata. The playlist bind mount must also be writable by
container UID 10001. If the service and game see the same absolute song path,
omit `USDX_GAME_SONG_ROOT`.

The web interface, Syncer API, and USDX status protocol have no authentication.
Keep them on a trusted network, or use an authenticated reverse proxy for HTTP.

## GitHub Actions and GHCR

Place this project at the root of its own GitHub repository. The
[image workflow](.github/workflows/image.yml) runs tests on Linux and Windows
and builds Linux `amd64` and `arm64` images for pushes and pull requests.
Non-PR runs publish to `ghcr.io/<owner>/<repository>` using `GITHUB_TOKEN`;
the default branch receives `latest`, branches receive branch tags, commits
receive SHA tags, and `v*` version tags receive version tags. Configure the
package's visibility or registry credentials as needed for deployment.

## Tests

After installing the project, run:

```sh
python -m unittest discover -s tests -v
```
