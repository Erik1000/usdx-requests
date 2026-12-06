"""Companion service for USDB Syncer and USDX's local status bridge."""

import asyncio
import json
import logging
import os
import sqlite3
import tempfile
import time
import uuid
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path, PurePosixPath, PureWindowsPath

import httpx
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

HERE = Path(__file__).resolve().parent
SYNCER = os.environ.get("USDB_SYNCER_URL", "http://127.0.0.1:8080").rstrip("/")
DATABASE = Path(os.environ.get("USDX_QUEUE_DB", "usdx-queue.sqlite3"))
STATUS_PORT = int(os.environ.get("USDX_STATUS_PORT", "8766"))
STATUS_HOST = os.environ.get("USDX_STATUS_HOST", "127.0.0.1")
SONG_ROOT = Path(os.environ.get("USDX_SONG_ROOT", "game/songs")).resolve()
PLAYLIST_DIR = os.environ.get("USDX_PLAYLIST_DIR", "")
GAME_SONG_ROOT = os.environ.get("USDX_GAME_SONG_ROOT", "")
QUEUE_MARKER = "#USDX_REQUESTS_QUEUE: "

game = {"online": False, "state": "offline", "artist": "", "title": ""}
connection_generation = 0
playlist_report = {"error": "", "items": {}}
logger = logging.getLogger(__name__)


@contextmanager
def db():
    connection = sqlite3.connect(DATABASE, timeout=5)
    connection.row_factory = sqlite3.Row
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def initialize():
    DATABASE.parent.mkdir(parents=True, exist_ok=True)
    with db() as con:
        con.execute("""CREATE TABLE IF NOT EXISTS queue (
            id TEXT PRIMARY KEY, song_id INTEGER NOT NULL, artist TEXT NOT NULL,
            title TEXT NOT NULL, requester TEXT NOT NULL, lyrics INTEGER NOT NULL,
            vocals INTEGER NOT NULL, state TEXT NOT NULL, message TEXT NOT NULL DEFAULT '',
            created REAL NOT NULL)""")
        con.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        con.execute("INSERT OR IGNORE INTO settings VALUES ('playlist_owner', ?)", (str(uuid.uuid4()),))


class QueueRequest(BaseModel):
    song_id: int = Field(gt=0)
    requester: str = Field(min_length=1, max_length=80)
    lyrics: bool = True
    vocals: bool = True


async def syncer(method, path, **kwargs):
    try:
        async with httpx.AsyncClient(base_url=SYNCER, timeout=10) as client:
            response = await client.request(method, path, **kwargs)
        if response.is_error:
            try:
                message = response.json().get("error", {}).get("message", response.text)
            except ValueError:
                message = response.text
            raise HTTPException(response.status_code, f"USDB Syncer: {message}")
        return response.json()
    except httpx.RequestError as exc:
        raise HTTPException(503, f"Cannot reach USDB Syncer: {exc}") from exc


async def request_download(song_id):
    status = await syncer("GET", f"/api/songs/{song_id}/download")
    if status.get("is_downloaded") or status.get("status_code") in (3, 4):
        return status
    try:
        return await syncer("POST", f"/api/songs/{song_id}/download", json={})
    except HTTPException as exc:
        # A concurrent request may have queued the same song. A pinned song also
        # returns 409, so only accept this after checking its actual state.
        if exc.status_code == 409:
            status = await syncer("GET", f"/api/songs/{song_id}/download")
            if status.get("is_downloaded") or status.get("status_code") in (3, 4):
                return status
        raise


def find_song_files(song_ids):
    """Resolve identities using Syncer's .usdb files; reject ambiguous copies."""
    matches = {song_id: set() for song_id in song_ids}
    if not matches:
        return {}
    root = SONG_ROOT.resolve()
    for metadata in root.rglob("*.usdb"):
        try:
            data = json.loads(metadata.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                continue
            song_id = data.get("song_id")
            if song_id not in matches or data.get("version") != 1:
                continue
            txt = data.get("txt")
            if not isinstance(txt, dict):
                continue
            name = txt.get("fname")
            if not isinstance(name, str) or Path(name).name != name:
                continue
            path = (metadata.parent / name).resolve()
            if path.is_relative_to(root) and path.is_file():
                matches[song_id].add(path)
        except (OSError, ValueError, TypeError):
            continue
    return {song_id: next(iter(paths)) if len(paths) == 1 else None
            for song_id, paths in matches.items()}


def find_song_file(song_id):
    return find_song_files({song_id})[song_id]


def game_song_path(song_file):
    """Translate the shared root to the path visible to the game, if needed."""
    relative = song_file.relative_to(SONG_ROOT.resolve())
    if not GAME_SONG_ROOT:
        value = str(song_file)
    else:
        path_class = PureWindowsPath if ('\\' in GAME_SONG_ROOT or
                                        (len(GAME_SONG_ROOT) > 1 and GAME_SONG_ROOT[1] == ':')) else PurePosixPath
        root = path_class(GAME_SONG_ROOT)
        if not root.is_absolute():
            raise ValueError("USDX_GAME_SONG_ROOT must be an absolute game-side path")
        value = str(root.joinpath(*relative.parts))
    if '\n' in value or '\r' in value:
        raise ValueError("Song path cannot be represented in a playlist")
    return value


def comparable_song_path(value):
    """Normalize status and playlist paths for matching across path styles."""
    return os.path.normcase(os.path.normpath(str(value).replace('\\', '/')))


def remove_started_request(song_file):
    """Remove the oldest ready request whose song has started in USDX."""
    if not isinstance(song_file, str) or not song_file:
        return False
    with db() as con:
        entries = [dict(row) for row in con.execute(
            "SELECT * FROM queue WHERE state='ready' ORDER BY created, rowid")]
        for item in entries:
            resolved = find_song_file(item['song_id'])
            if resolved is None:
                continue
            try:
                expected = game_song_path(resolved)
            except ValueError:
                continue
            if comparable_song_path(expected) == comparable_song_path(song_file):
                return bool(con.execute(
                    "DELETE FROM queue WHERE id=? AND state='ready'", (item['id'],)
                ).rowcount)
    return False


def playlist_text(entries, marker):
    """Return the playlist and the status of each request with a local song."""
    lines = [marker, "#Name: queue", "#FixedOrder: On", "#Songs:"]
    item_states = {}
    resolved = find_song_files({item['song_id'] for item in entries if item['state'] == 'ready'})
    for item in entries:
        if item['state'] != 'ready':
            continue
        song_id = item['song_id']
        song_file = resolved[song_id]
        if song_file is None:
            item_states[item['id']] = ("waiting", "Song file is missing or its USDB ID is ambiguous")
            continue
        try:
            path = game_song_path(song_file)
        except ValueError as exc:
            item_states[item['id']] = ("error", str(exc))
            continue
        artist = item['artist'].replace('\r', ' ').replace('\n', ' ').replace(':', '-') or '?'
        title = item['title'].replace('\r', ' ').replace('\n', ' ') or '?'
        if artist.startswith('#'):
            artist = '_' + artist
        lines.extend((f"#USDX_FILE: {path}", f"{artist} : {title}"))
        item_states[item['id']] = ("synced", "")
    return '\n'.join(lines) + '\n', item_states


def synchronize_playlist():
    """Reconcile the service-owned playlist without touching unrelated files."""
    with db() as con:
        entries = [dict(row) for row in con.execute("SELECT * FROM queue ORDER BY created, rowid")]
        marker = QUEUE_MARKER + con.execute("SELECT value FROM settings WHERE key='playlist_owner'").fetchone()[0]
    report = {"error": "", "items": {}}
    if not PLAYLIST_DIR:
        report['error'] = "Set USDX_PLAYLIST_DIR to the game's playlist directory"
        playlist_report.update(report)
        return

    directory = Path(PLAYLIST_DIR)
    target = directory / 'queue.upl'
    temp_name = None
    try:
        if not directory.is_dir():
            raise ValueError("The configured USDX playlist directory does not exist")
        if target.is_symlink():
            raise ValueError("queue.upl is a symbolic link; refusing to overwrite it")
        previous = None
        if target.exists():
            previous = target.read_text(encoding='utf-8')
            if previous.splitlines()[:1] != [marker]:
                raise ValueError("queue.upl already exists and is not managed by this USDX Requests database")
        contents, report['items'] = playlist_text(entries, marker)
        if contents != previous:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', newline='\n',
                                             dir=directory, prefix='.queue-', suffix='.tmp',
                                             delete=False) as temp:
                temp_name = temp.name
                temp.write(contents)
                temp.flush()
                os.fsync(temp.fileno())
            os.replace(temp_name, target)
            temp_name = None
    except ValueError as exc:
        report['error'] = f"Could not update USDX playlist: {exc}"
        report['items'] = {}
    except (OSError, UnicodeError) as exc:
        logger.warning("Could not update USDX playlist: %s", exc)
        report['error'] = "Could not read or write the USDX playlist; check directory access"
        report['items'] = {}
    finally:
        if temp_name is not None:
            try:
                os.unlink(temp_name)
            except OSError:
                pass
        playlist_report.update(report)


async def sync_playlist():
    # Serializing exports prevents an older snapshot from replacing a newer one.
    async with app.state.playlist_lock:
        await asyncio.to_thread(synchronize_playlist)


async def status_client(reader, writer):
    global connection_generation
    connection_generation += 1
    generation = connection_generation
    try:
        while True:
            line = await asyncio.wait_for(reader.readline(), timeout=6)
            if not line:
                break
            message = json.loads(line)
            if message.get("type") != "status" or message.get("state") not in ("idle", "playing", "paused"):
                continue
            if generation == connection_generation:
                game.update(online=True, state=message["state"], artist=message.get("artist", ""), title=message.get("title", ""))
                if message["state"] == "playing":
                    removed = await asyncio.to_thread(remove_started_request, message.get("song_file"))
                    if removed:
                        await sync_playlist()
    except (asyncio.TimeoutError, ValueError, ConnectionError):
        pass
    finally:
        if generation == connection_generation:
            game.update(online=False, state="offline", artist="", title="")
        writer.close()
        await writer.wait_closed()


async def update_downloads():
    next_playlist_check = 0
    while not app.state.worker_stop.is_set():
        changed = False
        with db() as con:
            ids = [row[0] for row in con.execute("SELECT DISTINCT song_id FROM queue WHERE state='downloading'")]
        for song_id in ids:
            try:
                status = await syncer("GET", f"/api/songs/{song_id}/download")
                if status.get("is_downloaded"):
                    with db() as con:
                        changed |= bool(con.execute("UPDATE queue SET state='ready', message='' WHERE song_id=? AND state='downloading'", (song_id,)).rowcount)
                elif status.get("status_code") == 5:
                    with db() as con:
                        changed |= bool(con.execute("UPDATE queue SET state='failed', message='Download failed in USDB Syncer' WHERE song_id=? AND state='downloading'", (song_id,)).rowcount)
                elif status.get("status_code") not in (3, 4):
                    with db() as con:
                        # The accepted job can take a moment to become visible.
                        changed |= bool(con.execute("UPDATE queue SET state='failed', message='Download stopped before both song and audio were available' WHERE song_id=? AND state='downloading' AND created<?", (song_id, time.time() - 30)).rowcount)
            except HTTPException:
                pass
        if changed or time.monotonic() >= next_playlist_check:
            await sync_playlist()
            next_playlist_check = time.monotonic() + 10
        try:
            await asyncio.wait_for(app.state.worker_stop.wait(), timeout=3)
        except asyncio.TimeoutError:
            pass


@asynccontextmanager
async def lifespan(app):
    initialize()
    app.state.playlist_lock = asyncio.Lock()
    app.state.worker_stop = asyncio.Event()
    await sync_playlist()
    listener = await asyncio.start_server(status_client, STATUS_HOST, STATUS_PORT)
    app.state.status_port = listener.sockets[0].getsockname()[1]
    worker = asyncio.create_task(update_downloads())
    try:
        yield
    finally:
        app.state.worker_stop.set()
        listener.close()
        await listener.wait_closed()
        await worker


app = FastAPI(title="USDX Requests", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")


@app.get("/")
async def index():
    return FileResponse(HERE / "static" / "index.html")


@app.get("/api/songs")
async def songs(search: str = Query(default="", max_length=200), offset: int = Query(default=0, ge=0)):
    return await syncer("GET", "/api/songs", params={"search": search, "limit": 30, "offset": offset})


@app.post("/api/songs/{song_id}/download")
async def download(song_id: int):
    return await request_download(song_id)


@app.get("/api/status")
async def status():
    return {**game, "playlist_error": playlist_report['error']}


@app.get("/api/queue")
async def queue():
    with db() as con:
        entries = [dict(row) for row in con.execute("SELECT * FROM queue ORDER BY created, rowid")]
    for item in entries:
        state, message = playlist_report['items'].get(item['id'], ("waiting", ""))
        if item['state'] == 'ready' and playlist_report['error']:
            state, message = 'error', playlist_report['error']
        item.update(playlist_status=state, playlist_message=message)
    return entries


@app.post("/api/queue", status_code=201)
async def enqueue(request: QueueRequest):
    requester = request.requester.strip()
    if not requester:
        raise HTTPException(422, "Please enter your name")
    song = await syncer("GET", f"/api/songs/{request.song_id}")
    status = await request_download(request.song_id)
    item = (str(uuid.uuid4()), request.song_id, song["artist"], song["title"], requester,
            int(request.lyrics), int(request.vocals), "ready" if status.get("is_downloaded") else "downloading", "", time.time())
    with db() as con:
        con.execute("INSERT INTO queue VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", item)
    await sync_playlist()
    return {"id": item[0], "state": item[7]}


@app.delete("/api/queue/{request_id}", status_code=204)
async def remove(request_id: str):
    with db() as con:
        cur = con.execute("DELETE FROM queue WHERE id=? AND state IN ('ready','downloading','failed')", (request_id,))
        if not cur.rowcount:
            raise HTTPException(404, "Queue entry not found or cannot be removed")
    await sync_playlist()
