"""Companion service for USDB Syncer and USDX's local status bridge."""

import asyncio
import json
import os
import sqlite3
import time
import uuid
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path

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

game = {"online": False, "state": "offline", "artist": "", "title": ""}
connection_generation = 0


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


def find_song_file(song_id):
    """Resolve identity using Syncer's .usdb files; reject ambiguous copies."""
    matches = set()
    root = SONG_ROOT.resolve()
    for metadata in root.rglob("*.usdb"):
        try:
            data = json.loads(metadata.read_text(encoding="utf-8"))
            if data.get("song_id") != song_id or data.get("version") != 1:
                continue
            name = (data.get("txt") or {}).get("fname")
            if not isinstance(name, str) or Path(name).name != name:
                continue
            path = (metadata.parent / name).resolve()
            if path.is_relative_to(root) and path.is_file():
                matches.add(path)
        except (OSError, ValueError, TypeError):
            continue
    if len(matches) != 1:
        return None
    return next(iter(matches))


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
    except (asyncio.TimeoutError, ValueError, ConnectionError):
        pass
    finally:
        if generation == connection_generation:
            game.update(online=False, state="offline", artist="", title="")
        writer.close()
        await writer.wait_closed()


async def update_downloads():
    while True:
        with db() as con:
            ids = [row[0] for row in con.execute("SELECT DISTINCT song_id FROM queue WHERE state='downloading'")]
        for song_id in ids:
            try:
                status = await syncer("GET", f"/api/songs/{song_id}/download")
                if status.get("is_downloaded"):
                    with db() as con:
                        con.execute("UPDATE queue SET state='ready', message='' WHERE song_id=? AND state='downloading'", (song_id,))
                elif status.get("status_code") == 5:
                    with db() as con:
                        con.execute("UPDATE queue SET state='failed', message='Download failed in USDB Syncer' WHERE song_id=? AND state='downloading'", (song_id,))
                elif status.get("status_code") not in (3, 4):
                    with db() as con:
                        # The accepted job can take a moment to become visible.
                        con.execute("UPDATE queue SET state='failed', message='Download stopped before both song and audio were available' WHERE song_id=? AND state='downloading' AND created<?", (song_id, time.time() - 30))
            except HTTPException:
                pass
        await asyncio.sleep(3)


@asynccontextmanager
async def lifespan(app):
    initialize()
    listener = await asyncio.start_server(status_client, STATUS_HOST, STATUS_PORT)
    app.state.status_port = listener.sockets[0].getsockname()[1]
    worker = asyncio.create_task(update_downloads())
    try:
        yield
    finally:
        worker.cancel()
        listener.close()
        await listener.wait_closed()
        try:
            await worker
        except asyncio.CancelledError:
            pass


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
    return game


@app.get("/api/queue")
async def queue():
    with db() as con:
        return [dict(row) for row in con.execute("SELECT * FROM queue ORDER BY created, rowid")]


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
    return {"id": item[0], "state": item[7]}


@app.delete("/api/queue/{request_id}", status_code=204)
async def remove(request_id: str):
    with db() as con:
        cur = con.execute("DELETE FROM queue WHERE id=? AND state IN ('ready','downloading','failed')", (request_id,))
        if not cur.rowcount:
            raise HTTPException(404, "Queue entry not found or cannot be removed")
