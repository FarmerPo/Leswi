"""Host-owned, revocable capabilities for a single round's memory tools."""
import secrets
import threading


DENIED = '错误：这一轮已经结束，或者没有翻记忆的权限。'


class Channel:
    def __init__(self):
        self.lock, self.open_rounds = threading.Lock(), {}

    def register(self, tools):
        token = secrets.token_urlsafe(32)
        with self.lock:
            self.open_rounds[token] = (tools, threading.Lock())
        return token

    def close(self, token):
        with self.lock:
            entry = self.open_rounds.pop(token, None)
        if entry is not None:
            entry[0].close()

    def dispatch(self, body):
        body = body if isinstance(body, dict) else {}
        with self.lock:
            entry = self.open_rounds.get(str(body.get('token') or ''))
        if entry is None:
            return 403, {'text': DENIED}
        tools, lock = entry
        with lock:
            if tools.closed:
                return 403, {'text': DENIED}
            name = str(body.get('name') or '')
            if name not in {tool['name'] for tool in tools.tools}:
                return 400, {'text': '错误：没有这个记忆工具。'}
            try:
                text = tools.run(name, body.get('arguments') or {})
            except Exception:
                text = '错误：翻记录暂时失败。'
            # Revocation also suppresses results of a lookup already in flight.
            return (403, {'text': DENIED}) if tools.closed else (200, {'text': text})

    def answer(self, body):
        return self.dispatch(body)[1]
