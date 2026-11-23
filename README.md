# USDX Requests

A standalone FastAPI companion for UltraStar Deluxe and USDB Syncer. It searches
the Syncer catalog, starts downloads, saves song requests and displays USDX's
current singing status.

**Current limitation:** the USDX bridge only reports status. The queue does not
yet control the game or automatically play songs; lyrics and vocals preferences
are saved but are not applied by USDX.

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
| `USDX_SONG_ROOT` | `game/songs` | Shared song directory used by the future playback integration |

The song resolver reads Syncer's `.usdb` metadata to identify a song file by
USDB ID. It is not currently used to start songs.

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
