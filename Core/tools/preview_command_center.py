"""Loopback-only read-only bridge for dashboard QA; never a production service."""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit
import httpx
from tools.configure_railway_staging import STORE_PATH, BACKUP_KEY_PATH, PUBLIC_BASE_URL
from ahsan_os.crypto import decrypt_secret, read_key

secrets = json.loads(decrypt_secret(STORE_PATH.read_bytes(), read_key(BACKUP_KEY_PATH)).decode())
client = httpx.Client(base_url=PUBLIC_BASE_URL, headers={'Authorization': 'Bearer ' + secrets['CORE_SERVICE_SECRET']}, timeout=15)

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def handle_request(self):
        path = urlsplit(self.path).path
        allowed = (path.startswith('/v1/dashboard/') or path in {'/v1/gamification', '/v1/check-ins/daily-pulse/history'}
                   or path.startswith('/v1/reports/') or (path.startswith('/v1/insights/explanations/') and path.endswith('/evidence')))
        if self.headers.get('Authorization') != 'Bearer local-qa-only' or not (self.command == 'GET' and allowed or self.command == 'POST' and path == '/v1/assistant/query'):
            self.send_error(403)
            return
        size = int(self.headers.get('Content-Length', 0))
        if size > 16384:
            self.send_error(413)
            return
        try:
            response = client.request(self.command, self.path, content=self.rfile.read(size) if size else None,
                                      headers={'Content-Type': 'application/json'})
            self.send_response(response.status_code)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(response.content)))
            self.end_headers()
            self.wfile.write(response.content)
        except Exception:
            self.send_error(503)

    do_GET = handle_request
    do_POST = handle_request

if __name__ == '__main__':
    print('Read-only QA bridge ready on http://127.0.0.1:4319', flush=True)
    ThreadingHTTPServer(('127.0.0.1', 4319), Handler).serve_forever()
