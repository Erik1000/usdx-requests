import json
import os
import socket
import tempfile
import time
import unittest
from pathlib import Path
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
        self.port = patch.object(service, 'STATUS_PORT', 0)
        self.host = patch.object(service, 'STATUS_HOST', '127.0.0.1')
        for item in (self.db, self.root, self.port, self.host):
            item.start()
            self.addCleanup(item.stop)
        self.client = TestClient(service.app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def test_request_persists_names_and_options_independently(self):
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

    def test_whitespace_requester_rejected(self):
        self.assertEqual(self.client.post('/api/queue', json={'song_id': 9, 'requester': '  '}).status_code, 422)

    def test_installed_frontend_is_served(self):
        self.assertIn('Song requests', self.client.get('/').text)
        response = self.client.get('/static/app.js')
        self.assertEqual(response.status_code, 200)
        self.assertIn('loadSongs', response.text)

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


if __name__ == '__main__':
    unittest.main()
