"""An opt-in LAN listener for one phone. Only the authenticated local window can start or approve it."""
import datetime
import ipaddress
import json
import pathlib
import secrets
import socket
import ssl
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import lanes, phone, phone_qr

NETWORKS = tuple(map(ipaddress.ip_network, ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16')))
STATIC = pathlib.Path(__file__).with_name('webui')
PAGES = {'/': ('phone.html', 'text/html; charset=utf-8'), '/phone.js': ('phone.js', 'text/javascript; charset=utf-8'),
         '/phone-rich.js': ('phone-rich.js', 'text/javascript; charset=utf-8'),
         '/phone.css': ('phone.css', 'text/css; charset=utf-8'), '/icon.svg': ('icon.svg', 'image/svg+xml')}
PAIR_SECONDS = 180
SESSION_SECONDS = 7200
# After an ending, the paired phone is still told why for a while, instead of finding the port gone and
# retrying as if the network had dropped. Only refusals are answered then; nothing is extended.
LINGER_SECONDS = 180


class Ended(PermissionError):
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def private(address):
    return any(ipaddress.ip_address(address) in network for network in NETWORKS)


def addresses():
    try:
        rows = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET, socket.SOCK_STREAM)
    except OSError:
        return []
    return list(dict.fromkeys(r[4][0] for r in rows if private(r[4][0])))


def tls(address):
    from . import vendor  # noqa: F401
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, 'Leswi')])
    now = datetime.datetime.now(datetime.UTC)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(minutes=5))
            .not_valid_after(now + datetime.timedelta(hours=3))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(address))]), critical=False)
            .sign(key, hashes.SHA256()))
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    password = secrets.token_hex(32).encode()
    pem = serialization.Encoding.PEM
    with tempfile.TemporaryDirectory(prefix='leswi-phone-') as folder:
        chain = pathlib.Path(folder) / 'phone.pem'
        chain.write_bytes(cert.public_bytes(pem) + key.private_bytes(
            pem, serialization.PrivateFormat.PKCS8, serialization.BestAvailableEncryption(password)))
        ctx.load_cert_chain(chain, password=password)
    return ctx, cert.fingerprint(hashes.SHA256()).hex(':').upper()


class Server(ThreadingHTTPServer):
    allow_reuse_address = False

    def __init__(self, app, chat, address):
        self.app, self.work = app, phone.Work(app, chat)
        self.routes = {self.work.key: self.work}
        self.keep_spaces = False
        self.offer = self.offer_key = None
        self.ctx, self.fingerprint = tls(address)
        self.peer = self.code = self.token = None
        self.approved = self.closed = False
        self.reason = self.gone = None
        self.linger = 0
        self.deadline = time.monotonic() + PAIR_SECONDS
        self.render = threading.Lock()
        self.receiving = threading.Lock()
        self.slots = threading.BoundedSemaphore(10)
        super().__init__((address, 0), Handler)
        self.authority = f'{address}:{self.server_port}'
        self.origin = 'https://' + self.authority
        self.qr = phone_qr.matrix(self.origin + '/')
        self.timeout = 0.5

    def run(self):
        try:
            while not self.closed and time.monotonic() < self.deadline:
                self.handle_request()
            with self.app.space_lock:
                self.active()  # names why it ended when the time ran out
            while time.monotonic() < self.linger:
                self.handle_request()
        finally:
            with self.app.space_lock:
                self.close()
            self.server_close()

    def verify_request(self, request, client_address):
        return private(client_address[0]) and self.slots.acquire(blocking=False)

    def process_request_thread(self, request, client_address):
        try:
            request.settimeout(8)
            with self.ctx.wrap_socket(request, server_side=True) as conn:
                self.finish_request(conn, client_address)
        except OSError:
            pass
        finally:
            self.slots.release()

    def active(self):
        if self.closed:
            return False
        reason = ''
        if time.monotonic() >= self.deadline:
            reason = 'expired' if self.approved else 'pairing'
        else:
            for work in self.routes.values():
                if not work.lane and (reason := work.ended(background=self.keep_spaces)):
                    break
        if reason:
            self.close(reason)
        return not reason

    def close(self, reason='space'):
        # Callers outside this file close it on a space switch or when Leswi quits.
        if not self.closed and self.token:
            self.reason, self.gone = reason, (self.peer, self.token)
            self.linger = time.monotonic() + LINGER_SECONDS
        self.closed = True
        self.token = self.code = None
        self.approved = False
        if self.app.phone is self:
            self.app.phone = None

    def shared(self, chat):
        return any(w.chat is chat for w in self.routes.values())

    def directory(self):
        # Send only the labels and opaque session-local keys of explicitly granted conversations.
        out = []
        for main in self.routes.values():
            if main.lane:
                continue
            titles = lanes.titles(main.net)
            threads = [dict(key=w.key, title=titles.get(w.lane, w.lane)) for w in self.routes.values()
                       if w.chat is main.chat and w.lane]
            out.append(dict(phone.context(main.chat), key=main.key, threads=threads, create=main.allow_new))
        return out

    def desktop(self):
        chat = self.app.view
        info = dict(phone.context(chat), url=self.origin + '/', fingerprint=self.fingerprint,
                    qr=self.qr if not self.peer else None, peer=self.peer, approved=self.approved,
                    seconds=max(0, int(self.deadline - time.monotonic())))
        if self.approved:
            directory = self.directory()
            active = next((d for d in directory if self.routes[d['key']].chat is chat), None)
            given = {w.lane for w in self.routes.values() if w.chat is chat}
            titles = lanes.titles(chat.net)
            options = [dict(lane=name, title=titles.get(name, name)) for name in lanes.all_lanes(chat.net)
                       if name not in given and lanes.clean(name) == name] if active else []
            # A delayed click must not add a space or a project other than the one shown.
            offer = (chat.net, chat.space_id, chat.project(), chat.power_members(), phone.context(chat),
                     active, options, self.keep_spaces)
            if self.offer != offer:
                self.offer, self.offer_key = offer, secrets.token_hex(16)
            info.update(grant=self.offer_key, active=active, options=options, keep=self.keep_spaces,
                        shared=[d['space'] for d in directory])
        return info

    def extend(self, body):
        info = self.desktop()
        if not self.approved or body.get('grant') != info['grant']:
            raise ValueError('授权范围已变化，请重新核对。')
        chat, active, kind = self.app.view, info['active'], body.get('kind')
        if kind == 'keep' and active:
            self.keep_spaces = True
        elif kind == 'space' and self.keep_spaces and not active:
            self.add_route(chat)
        elif kind == 'new' and active:
            self.routes[active['key']].allow_new = True
        elif kind == 'thread' and active and any(o['lane'] == body.get('lane') for o in info['options']):
            self.add_route(chat, body['lane'])
        else:
            raise ValueError('授权范围已变化，请重新核对。')

    def add_route(self, chat, lane=''):
        if len(self.routes) >= 24:
            raise ValueError('本次连接最多可用 24 个对话。')
        work = phone.Work(self.app, chat, lane)
        self.routes[work.key] = work
        return work

    def new_thread(self, work):
        if work.lane or not work.allow_new:
            raise ValueError()
        # A new phone never picks a name that could reopen a closed or renamed desktop thread.
        lane = '手机对话 ' + secrets.token_hex(6)
        with work.net.lock:
            if (work.net.db.execute('SELECT 1 FROM originals WHERE lane=? LIMIT 1', (lane,)).fetchone()
                    or lane in lanes.all_lanes(work.net) or lane in lanes.titles(work.net).values()
                    or any(w.lane == lane for w in self.routes.values())):
                raise ValueError()
        return {'key': self.add_route(work.chat, lane).key}

    def approve(self, code):
        if not self.code or code != self.code:
            raise ValueError('配对码不对，请核对手机上的六位数字。')
        self.approved, self.code = True, None
        self.deadline = time.monotonic() + SESSION_SECONDS

    def dispatch(self, path, peer, token, body):
        # Serialized with desktop space/project changes and revocation. Never proxy a desktop URL.
        with self.app.space_lock:
            if not self.active():
                if self.gone and peer == self.gone[0] and secrets.compare_digest(self.gone[1], token):
                    raise Ended(self.reason)
                raise PermissionError()
            if path == '/pair' and not self.peer:
                self.token, self.code = secrets.token_urlsafe(32), f'{secrets.randbelow(1000000):06d}'
                self.peer = peer
                # A remembered phone may close the tab before approval. The pending token
                # can never outlive the remaining approval window plus a full session.
                return {'token': self.token, 'code': self.code,
                        'restoreMs': int(1000 * (self.deadline - time.monotonic() + SESSION_SECONDS))}
            if not self.token or peer != self.peer or not secrets.compare_digest(self.token, token):
                raise PermissionError()
            if path == '/leave':
                self.close('left')
                return {'ok': True}
            if not self.approved:
                if path == '/state':
                    return {'code': self.code}
                raise PermissionError()
            # The initial route remains the default forever. Changing tabs in one browser cannot
            # retarget a queued upload, a retry or a second tab's task/review/file request.
            work = self.routes.get(body.get('route', self.work.key))
            if not work:
                raise ValueError()
            if path == '/new-thread':
                return self.new_thread(work)
            if path in ('/send', '/send-files') and body.get('id') not in work.sent:
                # The original rate and count limits apply to the device, not once per tab.
                # A retry cannot reuse another conversation's request ID to dispatch twice.
                if (any(body.get('id') in w.sent for w in self.routes.values())
                        or sum(len(w.sent) for w in self.routes.values()) >= 500
                        or time.monotonic() - max(w.last_send for w in self.routes.values()) < 1):
                    raise ValueError()
            if path == '/state':
                state = work.action(path, body)
                state.update(route=work.key, directory=self.directory())
                state['restoreMs'] = max(0, int(1000 * (self.deadline - time.monotonic())))
                return state
            if path != '/document':
                return work.action(path, body)
            source = phone.read_file(work.chat, body, document=True, lane=work.lane)
            if not self.render.acquire(blocking=False):
                raise ValueError()
        # Rendering may take seconds. Never block revocation, chat polling or a desktop workspace change.
        try:
            doc = phone.preview_document(*source, body.get('page', 1))
        finally:
            self.render.release()
        with self.app.space_lock:
            if not self.active() or self.routes.get(work.key) is not work or not self.approved or self.token != token or self.peer != peer:
                raise PermissionError()
            return doc


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, value, kind='application/json; charset=utf-8'):
        data = value if isinstance(value, bytes) else json.dumps(value, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Security-Policy', "default-src 'self'; img-src 'self' blob:; object-src 'none'; "
                         "frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.headers.get('Host') != self.server.authority or self.path not in PAGES:
            return self.reply(404, {})
        file, kind = PAGES[self.path]
        self.reply(200, (STATIC / file).read_bytes(), kind)

    def do_POST(self):
        if self.headers.get('Transfer-Encoding'):
            return self.reply(403, {})
        receiving = False
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if self.path == '/send-files' and 32768 < length <= 14 * 1024 * 1024:
                # Authenticate before buffering a larger request, then dispatch rechecks after the read.
                server = self.server
                with server.app.space_lock:
                    if (self.headers.get('Host') != server.authority or self.headers.get('Origin') != server.origin
                            or self.headers.get_content_type() != 'application/json' or not server.active()
                            or not server.approved or server.peer != self.client_address[0]
                            or not secrets.compare_digest(server.token, self.headers.get('X-Phone', ''))):
                        return self.reply(403, {})
                    receiving = server.receiving.acquire(blocking=False)
                    if not receiving:
                        return self.reply(429, {})
            elif not 0 < length <= 32768:
                if 32768 < length <= 65536:
                    self.rfile.read(length)  # Drain a bounded overrun so Windows delivers the refusal.
                return self.reply(413, {})
            raw = self.rfile.read(length)
            if (self.headers.get('Host') != self.server.authority or self.headers.get('Origin') != self.server.origin
                    or self.headers.get_content_type() != 'application/json'):
                return self.reply(403, {})
            body = json.loads(raw.decode())
            if not isinstance(body, dict):
                raise ValueError()
            result = self.server.dispatch(self.path, self.client_address[0], self.headers.get('X-Phone', ''), body)
        except Ended as e:
            return self.reply(403, {'ended': e.reason})
        except PermissionError:
            return self.reply(403, {})
        except (ValueError, KeyError, TypeError, RuntimeError, OSError):
            return self.reply(400, {})
        except Exception:
            return self.reply(500, {})
        finally:
            if receiving:
                self.server.receiving.release()
        if isinstance(result, tuple):
            return self.reply(200, *result)
        self.reply(200, result)


def desktop(app, chat, body):
    action = body.get('do')
    server = app.phone
    if server and not server.active():
        server = None
    if action == 'close' and server:
        server.close('closed')
        return {}
    info = phone.context(chat)
    if chat is not app.view:
        raise ValueError('请在当前工作空间连接手机。')
    if action == 'approve':
        if not server:
            raise ValueError('连接已过期，请重新开启。')
        server.approve(body.get('code'))
    if action == 'extend':
        if not server:
            raise ValueError('连接已过期，请重新开启。')
        server.extend(body)
    if server:
        return server.desktop()
    options = addresses()
    if action == 'open':
        address = body.get('address')
        if address not in options:
            raise ValueError('请先连接可信的局域网，再选择电脑的网络地址。')
        server = app.phone = Server(app, chat, address)
        threading.Thread(target=server.run, name='leswi-phone', daemon=True).start()
        return server.desktop()
    return dict(info, addresses=options)
