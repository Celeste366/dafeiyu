"""Authenticated external facade for the internal workbench.

The internal studio only listens on loopback and requires the in-memory
``X-Dafeiyu-Internal`` secret. This facade is the only unauthenticated
listener: it answers ``GET /healthz``, serves a minimal login page, and
otherwise proxies to the internal studio after cookie + Host/Origin checks.
"""
import hashlib
import hmac
import http.client
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LOGIN = ('<!doctype html><meta charset="utf-8"><title>大肥鱼工作台</title>'
         '<form method="post" action="/__login__">'
         '<input type="password" name="token" required autocomplete="current-password">'
         '<button type="submit">登录</button></form>')


class Facade:
    def __init__(self, token, internal_port, tier, *, allowed_hosts=(), behind_https=False):
        if isinstance(token, str):
            token = token.encode()
        self.token = token
        self.internal_port = internal_port
        self.tier = tier
        self.allowed = {h.lower() for h in allowed_hosts}
        self.behind_https = behind_https
        self.signing = secrets.token_bytes(32)
        self.failures = {}
        self.lock = threading.Lock()

    def allowed_host(self, host, port):
        host = (host or '').lower()
        if host in self.allowed:
            return True
        return host in {f'127.0.0.1:{port}', f'localhost:{port}', f'[::1]:{port}'}

    def cookie_value(self, expiry):
        mac = hmac.new(self.signing, str(expiry).encode(), hashlib.sha256).hexdigest()
        return f'{expiry}.{mac}'

    def valid_cookie(self, header):
        for part in (header or '').split(';'):
            part = part.strip()
            if part.startswith('dafeiyu' '_console='):
                value = part.partition('=')[2]
                expiry, _, mac = value.partition('.')
                try:
                    expiry = int(expiry)
                except ValueError:
                    return False
                expected = hmac.new(self.signing, str(expiry).encode(), hashlib.sha256).hexdigest()
                return expiry > time.time() and hmac.compare_digest(mac, expected)
        return False

    def throttled(self, ip):
        now = time.monotonic()
        with self.lock:
            hits = [t for t in self.failures.get(ip, []) if now - t < 60]
            self.failures[ip] = hits
            return len(hits) >= 5

    def record_failure(self, ip):
        with self.lock:
            self.failures.setdefault(ip, []).append(time.monotonic())


def make_handler(facade, public_port, internal_secret):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def log_message(self, *args):
            pass

        def _reply(self, code, body=b'', kind='text/plain; charset=utf-8', extra=()):
            self.send_response(code)
            self.send_header('Content-Type', kind)
            self.send_header('Content-Length', str(len(body)))
            for key, value in extra:
                self.send_header(key, value)
            self.end_headers()
            if body:
                self.wfile.write(body)

        def _host_ok(self):
            origin = self.headers.get('Origin')
            if origin:
                host = self.headers.get('Host', '')
                bare = origin.replace('http://', '').replace('https://', '').strip('/')
                if bare != host or not facade.allowed_host(host, public_port):
                    return False
            return facade.allowed_host(self.headers.get('Host', ''), public_port)

        def do_GET(self):
            if self.path == '/healthz':
                return self._reply(200, b'{"ok": true, "tier": "' + facade.tier.encode() + b'"}',
                                   'application/json')
            if not self._host_ok():
                return self._reply(403, '来源不被允许。已拒绝。'.encode())
            if not facade.valid_cookie(self.headers.get('Cookie')):
                return self._reply(200, LOGIN.encode(), 'text/html; charset=utf-8')
            self._proxy()

        def do_POST(self):
            if self.path == '/__login__':
                self._login()
                return
            if not self._host_ok() or not facade.valid_cookie(self.headers.get('Cookie')):
                return self._reply(403, '请先登录。'.encode())
            self._proxy()

        do_PUT = do_DELETE = do_PATCH = do_POST

        def _login(self):
            ip = self.client_address[0]
            length = int(self.headers.get('Content-Length') or 0)
            if length > 4096 or facade.throttled(ip):
                return self._reply(429, '尝试太频繁，请稍后再试。'.encode())
            body = self.rfile.read(length) if length else b''
            from urllib.parse import parse_qs
            token = parse_qs(body.decode('utf8', 'replace')).get('token', [''])[0]
            if not hmac.compare_digest(token.encode(), facade.token):
                facade.record_failure(ip)
                return self._reply(401, '口令不对。未登录，工作台未打开。'.encode())
            expiry = int(time.time()) + 12 * 3600
            cookie = 'dafeiyu' '_console=' + facade.cookie_value(expiry) + '; HttpOnly; SameSite=Strict; Path=/'
            if facade.behind_https:
                cookie += '; Secure'
            self._reply(303, b'', extra=(('Location', '/'), ('Set-Cookie', cookie)))

        def _proxy(self):
            length = int(self.headers.get('Content-Length') or 0)
            if length > 64 * 1024 * 1024:
                return self._reply(413, '内容过大，已拒绝。'.encode())
            body = self.rfile.read(length) if length else b''
            headers = {}
            for name in ('X-ALuo', 'Range', 'Content-Type', 'Authorization'):
                if self.headers.get(name):
                    headers[name] = self.headers[name]
            headers['Host'] = f'127.0.0.1:{facade.internal_port}'
            headers['Origin'] = f'http://127.0.0.1:{facade.internal_port}'
            headers['X-Dafeiyu-Internal'] = internal_secret
            if self.headers.get('Transfer-Encoding'):
                return self._reply(411, '不支持分块传输。'.encode())
            conn = http.client.HTTPConnection('127.0.0.1', facade.internal_port, timeout=120)
            try:
                conn.request(self.command, self.path, body=body or None, headers=headers)
                response = conn.getresponse()
                data = response.read()
            except (OSError, http.client.HTTPException):
                return self._reply(503, '工作台还没准备好，请稍后再试。'.encode())
            finally:
                conn.close()
            self.send_response(response.status)
            for key, value in response.getheaders():
                if key.lower() in ('transfer-encoding', 'connection', 'content-length'):
                    continue
                self.send_header(key, value)
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    return Handler


def serve(facade, port, internal_secret):
    server = ThreadingHTTPServer(('0.0.0.0', port), make_handler(facade, port, internal_secret))
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server
