"""Loopback-only controls for the AutoCam custom browser dock in OBS."""
import json
import os
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


class Roster:
    def __init__(self, cameras, path):
        self.labels = {cam['scene']: cam.get('label', cam['source']) for cam in cameras}
        self.path = path
        self.lock = threading.RLock()
        self.current = None
        self.revision = 0
        try:
            saved = json.loads(path.read_text())
        except FileNotFoundError:
            saved = []
        if not isinstance(saved, list) or not all(isinstance(s, str) for s in saved):
            raise ValueError(f'Invalid AutoCam exclusions: {path}')
        self.disabled = frozenset(saved)

    def set_enabled(self, scene, enabled):
        if type(enabled) is not bool or not isinstance(scene, str):
            raise ValueError('Invalid camera toggle')
        with self.lock:
            if scene not in self.labels:
                raise ValueError('Unknown camera')
            updated = self.disabled - {scene} if enabled else self.disabled | {scene}
            if updated == self.disabled:
                return
            # A failed write must not be acknowledged or change the live roster.
            with tempfile.NamedTemporaryFile('w', dir=self.path.parent, delete=False) as tmp:
                try:
                    json.dump(sorted(updated), tmp)
                    tmp.write('\n')
                    tmp.close()
                    os.replace(tmp.name, self.path)
                finally:
                    Path(tmp.name).unlink(missing_ok=True)
            self.disabled = updated
            self.revision += 1
            print(f"AutoCam {'enabled' if enabled else 'excluded'}: {scene}", flush=True)

    def snapshot(self):
        with self.lock:
            return self.revision, self.disabled

    def status(self):
        with self.lock:
            return {'connected': self.current is not None, 'cameras': [
                {'scene': name, 'label': label, 'enabled': name not in self.disabled,
                 'program': self.current == name}
                for name, label in self.labels.items()
            ]}

    def switch(self, revision, scene, send):
        # A click during inference invalidates that entire decision. Serialize the
        # final OBS call with toggles so an acknowledged exclusion can't race a cut.
        with self.lock:
            if revision != self.revision or scene in self.disabled:
                return False
            send(scene)
            self.current = scene
            return True


def start_dock(roster, port=17863):
    page = Path(__file__).with_name('autocam_dock.html').read_bytes()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, code, body=b'', kind='application/json'):
            self.send_response(code)
            self.send_header('Content-Type', kind + '; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Security-Policy', "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")
            self.end_headers()
            self.wfile.write(body)

        def state(self):
            self.reply(200, json.dumps(roster.status()).encode())

        def do_GET(self):
            if self.headers.get('Host') != host:
                return self.reply(403)
            if self.path == '/':
                return self.reply(200, page, 'text/html')
            if self.path == '/roster':
                return self.state()
            self.reply(404)

        def do_POST(self):
            if self.path != '/roster':
                return self.reply(404)
            if (self.headers.get('Host') != host or self.headers.get('Origin') != 'http://' + host
                    or self.headers.get_content_type() != 'application/json'):
                return self.reply(403)
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 2048:
                    return self.reply(400)
                data = json.loads(self.rfile.read(length))
                if not isinstance(data, dict) or set(data) != {'scene', 'enabled'}:
                    return self.reply(400)
                roster.set_enabled(data['scene'], data['enabled'])
            except (ValueError, RecursionError):
                return self.reply(400)
            except OSError:
                return self.reply(500)
            self.state()

    server = ThreadingHTTPServer(('127.0.0.1', port), Handler)
    host = f'127.0.0.1:{server.server_port}'
    threading.Thread(target=server.serve_forever, daemon=True, name='autocam-dock').start()
    return server
