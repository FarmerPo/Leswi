"""Run the actual chat UI in an isolated headless Edge using its local DevTools port."""
import base64
import hashlib
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import time
from urllib.parse import urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, ProxyHandler


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


HTTP = build_opener(ProxyHandler({}), NoRedirect())


def wait_for(test, timeout, message, interval=.2, transient=()):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            value = test()
            if value:
                return value
        except transient:
            pass
        time.sleep(interval)
    raise TimeoutError(message)


class DevTools:
    def __init__(self, url):
        parsed = urlsplit(url)
        if parsed.scheme != 'ws' or parsed.hostname != '127.0.0.1':
            raise ValueError('Edge 只允许连接本机测试端口。')
        self.socket = socket.create_connection(('127.0.0.1', parsed.port), timeout=90)
        self.stream = self.socket.makefile('rb')
        self.serial = 0
        try:
            key = base64.b64encode(os.urandom(16)).decode()
            expected = base64.b64encode(hashlib.sha1((key + '258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest())
            self.socket.sendall((
                f'GET {parsed.path} HTTP/1.1\r\nHost: {parsed.netloc}\r\n'
                'Upgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Version: 13\r\n'
                f'Sec-WebSocket-Key: {key}\r\n\r\n').encode())
            status = self.stream.readline()
            headers = {}
            while (line := self.stream.readline()) not in (b'\r\n', b''):
                name, value = line.split(b':', 1)
                headers[name.lower()] = value.strip()
            if b' 101 ' not in status or headers.get(b'sec-websocket-accept') != expected:
                raise OSError('Edge 调试连接没有建立。')
        except BaseException:
            self.close()
            raise

    def close(self):
        self.stream.close()
        self.socket.close()

    def frame(self, opcode, payload):
        mask = os.urandom(4)
        length = len(payload)
        if length < 126:
            head = bytes((128 | opcode, 128 | length))
        elif length < 65536:
            head = bytes((128 | opcode, 254)) + struct.pack('!H', length)
        else:
            head = bytes((128 | opcode, 255)) + struct.pack('!Q', length)
        data = bytes(byte ^ mask[i % 4] for i, byte in enumerate(payload))
        self.socket.sendall(head + mask + data)

    def command(self, method, **params):
        self.serial += 1
        self.frame(1, json.dumps({'id': self.serial, 'method': method, 'params': params}).encode())
        fragments = bytearray()
        while True:
            first, second = self.stream.read(2)
            opcode, length = first & 15, second & 127
            if length >= 126:
                length = int.from_bytes(self.stream.read(2 if length == 126 else 8))
            payload = self.stream.read(length)
            if opcode == 8:
                raise ConnectionError('Edge 已关闭调试连接。')
            if opcode == 9:
                self.frame(10, payload)
            if opcode not in (0, 1):
                continue
            fragments.extend(payload)
            if first & 128:
                message = json.loads(fragments)
                fragments.clear()
                if message.get('id') == self.serial:
                    if 'error' in message:
                        raise RuntimeError(f'Edge 执行 {method} 失败。')
                    return message['result']

    def evaluate(self, expression):
        result = self.command('Runtime.evaluate', expression=expression, awaitPromise=True, returnByValue=True)
        if 'exceptionDetails' in result:
            raise RuntimeError('测试页面操作失败。')
        return result['result'].get('value')

    def screenshot(self, path):
        out = self.command('Page.captureScreenshot', format='png')
        Path(path).write_bytes(base64.b64decode(out['data']))


def browser(edge, profile, stack):
    process = subprocess.Popen(
        [edge, f'--user-data-dir={profile}', '--headless=new', '--remote-debugging-port=0',
         '--no-first-run', '--disable-sync', '--disable-extensions', '--no-default-browser-check',
         '--disable-background-networking',
         '--disable-features=msImplicitSignin,msEdgeSyncConsent,msSigninPromo,msEdgeWelcomePage',
         '--window-size=1280,900', 'about:blank'],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)

    def stop():
        if process.poll() is None:
            subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW, timeout=15)
            process.wait(timeout=15)

    stack.callback(stop)
    port_file = profile / 'DevToolsActivePort'
    port = wait_for(lambda: int(port_file.read_text(encoding='utf-8').splitlines()[0]), 30,
                    'Edge 没有打开测试端口。', transient=(OSError, IndexError, ValueError))

    def read_tab():
        with HTTP.open(f'http://127.0.0.1:{port}/json/list', timeout=3) as opened:
            return next((t for t in json.load(opened) if t['type'] == 'page'), None)

    tab = wait_for(read_tab, 15, 'Edge 没有打开测试页。', transient=(OSError, ValueError))
    dev = DevTools(tab['webSocketDebuggerUrl'])
    stack.callback(dev.close)
    return dev
