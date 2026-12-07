import json
import os
import socket
import tempfile
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

from usdx_requests import app as service


class WebTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = patch.object(service, 'DATABASE', Path(self.tmp.name) / 'queue.sqlite')
        self.root = patch.object(service, 'SONG_ROOT', Path(self.tmp.name))
        self.playlist_dir = Path(self.tmp.name) / 'playlists'
        self.playlist_dir.mkdir()
        self.playlist = patch.object(service, 'PLAYLIST_DIR', str(self.playlist_dir))
        self.game_root = patch.object(service, 'GAME_SONG_ROOT', '')
        self.game = patch.object(
            service,
            'game',
            {'online': True, 'state': 'idle', 'artist': '', 'title': ''},
        )
        self.port = patch.object(service, 'STATUS_PORT', 0)
        self.host = patch.object(service, 'STATUS_HOST', '127.0.0.1')
        for item in (self.db, self.root, self.port, self.host, self.playlist, self.game_root, self.game):
            item.start()
            self.addCleanup(item.stop)
        self.client = TestClient(service.app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def test_request_persists_names_and_options_independently(self):
        self.create_song()
        async def fake(method, path, **kwargs):
            if path.endswith('/download'):
                return {'status_code': 1, 'is_downloaded': True}
            return {'song_id': 9, 'artist': 'Queen', 'title': 'Song'}
        with patch.object(service, 'syncer', side_effect=fake):
            one = self.client.post('/api/queue', json={'song_id': 9, 'requester': ' Alice ', 'vocals': False})
            two = self.client.post('/api/queue', json={'song_id': 9, 'requester': 'Bob', 'lyrics': False})
        self.assertEqual(one.status_code, 201)
        self.assertEqual(two.status_code, 201)
        rows = self.client.get('/api/queue').json()
        self.assertEqual([(r['requester'], r['lyrics'], r['vocals'], r['state']) for r in rows],
                         [('Alice', 1, 0, 'ready'), ('Bob', 0, 1, 'ready')])
        self.assertEqual(self.client.delete('/api/queue/' + one.json()['id']).status_code, 204)
        self.assertEqual(len(self.client.get('/api/queue').json()), 1)

    def test_conflict_requires_verified_active_download(self):
        calls = []
        async def fake(method, path, **kwargs):
            calls.append(method)
            if method == 'POST':
                raise HTTPException(409, 'pinned')
            return {'status_code': 0, 'is_downloaded': False}
        with patch.object(service, 'syncer', side_effect=fake):
            result = self.client.post('/api/songs/9/download')
        self.assertEqual(result.status_code, 409)
        self.assertEqual(calls, ['GET', 'POST', 'GET'])
        with service.db() as con:
            request = con.execute(
                'SELECT state, status, response FROM download_requests'
            ).fetchone()
        self.assertEqual(request['state'], 'failed')
        self.assertEqual(request['status'], 'HTTP 409')
        self.assertIn('pinned', request['response'])

    def test_queue_request_requires_running_game(self):
        with patch.object(
            service,
            'game',
            {'online': False, 'state': 'offline', 'artist': '', 'title': ''},
        ):
            response = self.client.post('/api/queue', json={'song_id': 9})
        self.assertEqual(response.status_code, 409)
        self.assertIn('only available while USDX is running', response.json()['detail'])

    def test_resolve_metadata_and_reject_ambiguous_or_escaping_paths(self):
        root = Path(self.tmp.name).resolve()
        (root / 'one.txt').write_text('song', encoding='utf8')
        (root / 'a.usdb').write_text(json.dumps({'version': 1, 'song_id': 9, 'txt': {'fname': 'one.txt'}}), encoding='utf8')
        self.assertEqual(service.find_song_file(9), root / 'one.txt')
        (root / 'two.txt').write_text('song', encoding='utf8')
        (root / 'b.usdb').write_text(json.dumps({'version': 1, 'song_id': 9, 'txt': {'fname': 'two.txt'}}), encoding='utf8')
        self.assertIsNone(service.find_song_file(9))
        (root / 'b.usdb').write_text(json.dumps({'version': 1, 'song_id': 9, 'txt': {'fname': '../other.txt'}}), encoding='utf8')
        self.assertEqual(service.find_song_file(9), root / 'one.txt')

    def test_requester_is_optional(self):
        self.create_song()
        async def fake(method, path, **kwargs):
            if path.endswith('/download'):
                return {'status_code': 1, 'is_downloaded': True}
            return {'song_id': 9, 'artist': 'Queen', 'title': 'Song'}
        with patch.object(service, 'syncer', side_effect=fake):
            response = self.client.post('/api/queue', json={'song_id': 9})
        self.assertEqual(response.status_code, 201)
        self.assertEqual(self.client.get('/api/queue').json()[0]['requester'], '')

    def create_song(self, song_id=9, available=True):
        directory = Path(self.tmp.name) / 'songs' / 'a song'
        directory.mkdir(parents=True, exist_ok=True)
        song = directory / 'song.txt'
        audio = directory / 'song.mp3'
        if available:
            song.write_text('#TITLE:Song\n', encoding='utf8')
            audio.write_bytes(b'audio')
        (directory / 'a.usdb').write_text(json.dumps({
            'version': 1, 'song_id': song_id, 'txt': {'fname': 'song.txt'},
            'audio': {'fname': 'song.mp3'}
        }), encoding='utf8')
        return song.resolve()

    def test_requests_are_mirrored_to_owned_playlist_and_removed(self):
        song = self.create_song()
        async def fake(method, path, **kwargs):
            if path.endswith('/download'):
                return {'status_code': 1, 'is_downloaded': True}
            return {'song_id': 9, 'artist': 'Queen', 'title': 'Song'}
        with patch.object(service, 'syncer', side_effect=fake):
            one = self.client.post('/api/queue', json={'song_id': 9, 'requester': 'Alice'}).json()
            two = self.client.post('/api/queue', json={'song_id': 9, 'requester': 'Bob'}).json()
        path = self.playlist_dir / 'queue.upl'
        contents = path.read_text(encoding='utf8')
        self.assertIn('#FixedOrder: On', contents)
        self.assertEqual(contents.count('#USDX_FILE: ' + str(song)), 2)
        self.assertEqual([x['playlist_status'] for x in self.client.get('/api/queue').json()], ['synced', 'synced'])
        self.assertEqual(self.client.delete('/api/queue/' + one['id']).status_code, 204)
        self.assertEqual(path.read_text(encoding='utf8').count('#USDX_FILE:'), 1)
        self.assertEqual(self.client.delete('/api/queue/' + two['id']).status_code, 204)
        self.assertNotIn('#USDX_FILE:', path.read_text(encoding='utf8'))

    def test_unowned_playlist_is_never_overwritten(self):
        self.create_song()
        path = self.playlist_dir / 'queue.upl'
        path.write_text('#Name: My own queue\n', encoding='utf8')
        async def fake(method, route, **kwargs):
            if route.endswith('/download'):
                return {'status_code': 1, 'is_downloaded': True}
            return {'song_id': 9, 'artist': 'Queen', 'title': 'Song'}
        with patch.object(service, 'syncer', side_effect=fake):
            result = self.client.post('/api/queue', json={'song_id': 9, 'requester': 'Alice'})
        self.assertEqual(result.status_code, 201)
        self.assertEqual(path.read_text(encoding='utf8'), '#Name: My own queue\n')
        self.assertEqual(self.client.get('/api/queue').json()[0]['playlist_status'], 'error')
        self.assertIn('not managed', self.client.get('/api/status').json()['playlist_error'])

    def test_playlist_from_a_different_database_is_not_overwritten(self):
        path = self.playlist_dir / 'queue.upl'
        existing = '#USDX_REQUESTS_QUEUE: another-database\n#Name: queue\n'
        path.write_text(existing, encoding='utf8')
        service.synchronize_playlist()
        self.assertEqual(path.read_text(encoding='utf8'), existing)
        self.assertIn('not managed', service.playlist_report['error'])

    def test_download_is_exported_after_syncer_confirms_completion(self):
        song = self.create_song(available=False)
        download = {'done': False}
        async def fake(method, route, **kwargs):
            if route.endswith('/download'):
                return {'status_code': 1 if download['done'] else 3,
                        'is_downloaded': download['done']}
            return {'song_id': 9, 'artist': 'Queen', 'title': 'Song'}
        with patch.object(service, 'syncer', side_effect=fake):
            response = self.client.post('/api/queue', json={'song_id': 9, 'requester': 'Alice'})
            self.assertEqual(response.json()['state'], 'downloading')
            path = self.playlist_dir / 'queue.upl'
            self.assertNotIn('#USDX_FILE:', path.read_text(encoding='utf8'))
            download['done'] = True
            song.write_text('#TITLE:Song\n', encoding='utf8')
            song.with_suffix('.mp3').write_bytes(b'audio')
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                item = self.client.get('/api/queue').json()[0]
                if item['playlist_status'] == 'synced':
                    break
                time.sleep(.1)
            self.assertEqual(item['state'], 'ready')
            self.assertEqual(item['playlist_status'], 'synced')
            self.assertIn('#USDX_FILE: ' + str(song), path.read_text(encoding='utf8'))

    def test_request_downloads_via_syncer_http_and_updates_playlist(self):
        song = self.create_song(available=False)
        state = {'queued': False, 'done': False}

        class FakeSyncer(BaseHTTPRequestHandler):
            def reply(self, body, code=200):
                payload = json.dumps(body).encode()
                self.send_response(code)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_GET(self):
                if self.path == '/api/songs/9':
                    self.reply({'song_id': 9, 'artist': 'Queen', 'title': 'Song'})
                elif self.path == '/api/songs/9/download':
                    self.reply({'status_code': 1 if state['done'] else (3 if state['queued'] else 0),
                                'is_downloaded': state['done']})
                else:
                    self.send_error(404)

            def do_POST(self):
                if self.path != '/api/songs/9/download':
                    self.send_error(404)
                    return
                self.rfile.read(int(self.headers.get('Content-Length', '0')))
                state['queued'] = True
                self.reply({'status_code': 3, 'is_downloaded': False}, 202)

            def log_message(self, format, *args):
                pass

        server = ThreadingHTTPServer(('127.0.0.1', 0), FakeSyncer)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with patch.object(service, 'SYNCER', f'http://127.0.0.1:{server.server_port}'):
                response = self.client.post('/api/queue', json={'song_id': 9, 'requester': 'Alice'})
                self.assertEqual(response.status_code, 201)
                self.assertTrue(state['queued'])
                state['done'] = True
                song.write_text('#TITLE:Song\n', encoding='utf8')
                song.with_suffix('.mp3').write_bytes(b'audio')
                deadline = time.monotonic() + 8
                while time.monotonic() < deadline:
                    entry = self.client.get('/api/queue').json()[0]
                    if entry['playlist_status'] == 'synced':
                        break
                    time.sleep(.1)
                self.assertEqual(entry['playlist_status'], 'synced')
                self.assertIn('#USDX_FILE: ' + str(song), (self.playlist_dir / 'queue.upl').read_text(encoding='utf8'))
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_game_path_translation_and_ambiguous_song(self):
        song = self.create_song()
        (Path(self.tmp.name) / 'invalid.usdb').write_text('[]', encoding='utf8')
        self.assertEqual(service.find_song_file(9), song)
        with patch.object(service, 'GAME_SONG_ROOT', r'C:\Music'):
            self.assertEqual(service.game_song_path(song), r'C:\Music\songs\a song\song.txt')
        duplicate = Path(self.tmp.name) / 'other'
        duplicate.mkdir()
        (duplicate / 'two.txt').write_text('song', encoding='utf8')
        (duplicate / 'b.usdb').write_text(json.dumps({'version': 1, 'song_id': 9, 'txt': {'fname': 'two.txt'}}), encoding='utf8')
        self.assertIsNone(service.find_song_file(9))

    def test_installed_frontend_is_served(self):
        self.assertIn('Song requests', self.client.get('/').text)
        response = self.client.get('/static/app.js')
        self.assertEqual(response.status_code, 200)
        self.assertIn('loadSongs', response.text)

    def test_search_results_and_request_snapshot_are_persisted(self):
        song = {'song_id': 9, 'artist': 'Queen', 'title': 'Song', 'language': 'en'}
        async def fake(method, path, **kwargs):
            if path == '/api/songs':
                return [song]
            if path.endswith('/download'):
                return {'status': 'Synchronized'}
            return song
        with patch.object(service, 'syncer', side_effect=fake):
            with patch.object(
                service,
                'song_files_available',
                side_effect=AssertionError('search must not scan local song files'),
            ):
                search_result = self.client.get('/api/songs?search=queen').json()
            self.client.post('/api/queue', json={'song_id': 9, 'requester': 'Alice'})
        with service.db() as con:
            snapshot = con.execute('SELECT data FROM song_snapshots WHERE song_id=9').fetchone()
            search = con.execute('SELECT query, results FROM searches').fetchone()
            request = con.execute('SELECT requester, song_data FROM queue').fetchone()
        self.assertIn('language', json.loads(snapshot['data']))
        self.assertEqual(search['query'], 'queen')
        self.assertIn('Queen', search['results'])
        self.assertEqual(search_result[0]['download_status'], 'Synchronized')
        self.assertIn('Queen', request['song_data'])

    def test_real_status_connection_and_disconnect(self):
        with socket.create_connection(('127.0.0.1', service.app.state.status_port)) as sock:
            sock.sendall(json.dumps({'type': 'status', 'state': 'playing', 'artist': 'Björk', 'title': 'Song', 'song_file': '/private/song.txt'}).encode() + b'\n')
            for _ in range(50):
                state = self.client.get('/api/status').json()
                if state['online']:
                    break
                time.sleep(.02)
            self.assertEqual(state['state'], 'playing')
            self.assertEqual(state['artist'], 'Björk')
            self.assertNotIn('song_file', state)
        for _ in range(50):
            state = self.client.get('/api/status').json()
            if not state['online']:
                break
            time.sleep(.02)
        self.assertFalse(state['online'])

    def test_started_song_is_removed_from_queue(self):
        song = self.create_song()
        async def fake(method, path, **kwargs):
            if path.endswith('/download'):
                return {'status_code': 1, 'is_downloaded': True}
            return {'song_id': 9, 'artist': 'Queen', 'title': 'Song'}
        with patch.object(service, 'syncer', side_effect=fake):
            request_id = self.client.post('/api/queue', json={
                'song_id': 9, 'requester': 'Alice'}).json()['id']
            with socket.create_connection(('127.0.0.1', service.app.state.status_port)) as sock:
                sock.sendall(json.dumps({
                    'type': 'status', 'state': 'playing', 'artist': 'Queen',
                    'title': 'Song', 'song_file': str(song)}).encode() + b'\n')
                deadline = time.monotonic() + 2
                while time.monotonic() < deadline:
                    if not self.client.get('/api/queue').json():
                        break
                    time.sleep(.02)
        self.assertEqual(self.client.get('/api/queue').json(), [])
        with service.db() as con:
            self.assertEqual(con.execute('SELECT state FROM queue WHERE id=?', (request_id,)).fetchone()[0], 'played')
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            if not (self.playlist_dir / 'queue.upl').read_text(encoding='utf8').count('#USDX_FILE: ' + str(song)):
                break
            time.sleep(.02)
        self.assertFalse((self.playlist_dir / 'queue.upl').read_text(encoding='utf8').count('#USDX_FILE: ' + str(song)))

    def test_admin_lists_syncer_status_and_csv(self):
        self.create_song()
        async def fake(method, path, **kwargs):
            if path.endswith('/download'):
                return {'status': 'Synchronized'}
            return {'song_id': 9, 'artist': 'Queen', 'title': 'Song'}
        with patch.object(service, 'ADMIN_PASSWORD', 'secret'), patch.object(service, 'syncer', side_effect=fake):
            self.client.post('/api/queue', json={'song_id': 9})
            self.assertEqual(self.client.get('/admin').status_code, 401)
            response = self.client.get('/api/admin/requests', auth=('admin', 'secret'))
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()[0]['usdb_status'], 'Synchronized')
            self.assertTrue(response.json()[0]['files_available'])
            csv_response = self.client.get('/api/admin/requests.csv', auth=('admin', 'secret'))
        self.assertIn('usdb_status', csv_response.text)


if __name__ == '__main__':
    unittest.main()
