"""Account quota snapshots, separate from per-call token accounting. No model calls or disk storage.

Sources: api-docs.deepseek.com/api/get-user-balance/;
developers.openai.com/codex/app-server (account/rateLimits/updated);
code.claude.com/docs/en/agent-sdk/typescript (SDKRateLimitEvent). Checked 2026-11-19.
"""
import http.client
import json
import math
import threading
import time
import urllib.parse
from decimal import Decimal, InvalidOperation
from datetime import datetime


def number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def money(value):
    if not isinstance(value, str):
        raise ValueError('余额格式不正确')
    try:
        amount = Decimal(value)
    except InvalidOperation:
        raise ValueError('余额格式不正确') from None
    if not amount.is_finite():
        raise ValueError('余额格式不正确')
    return str(amount)


def positive(balance):
    """Whether one currency line still has money; a spent or overdrawn line is not money."""
    try:
        return Decimal(balance['total']) > 0
    except (KeyError, TypeError, InvalidOperation):
        return False


def shown(balances):
    """The single number the member bar shows. The service can list more than one currency, and a listed line can be
    spent (or even in debt) while another one still has money, so money wins over an empty line and 人民币 wins among
    equals (user 2026-11-23: the bar showed 0 while the account still had money)."""
    pool = [b for b in balances if positive(b)] or list(balances)
    return next((b for b in pool if b.get('currency') == 'CNY'), pool[0]) if pool else None


class Quota:
    def __init__(self):
        self.snapshot = {}
        self.checked = float('-inf')
        self.stale = True  # asked once at start, then again after each paid call (user 2026-11-19)
        self.pending = None  # set while one "used up" answer is being doubted; the next look confirms it
        self.lock = threading.Lock()

    def spent(self):
        """A paid call just ended: the balance may have moved, so the next look asks the service again."""
        self.stale = True

    def codex(self, params):
        limits = params.get('rateLimitsByLimitId')
        if not isinstance(limits, dict) or not limits:
            single = params.get('rateLimits')
            limits = {'codex': single} if isinstance(single, dict) else {}
        windows = []
        for bucket, limit in limits.items():
            if not isinstance(limit, dict):
                continue
            for kind in ('primary', 'secondary'):
                window = limit.get(kind)
                if not isinstance(window, dict):
                    continue
                minutes, used, reset = (window.get(k) for k in ('windowDurationMins', 'usedPercent', 'resetsAt'))
                windows.append({'bucket': str(bucket), 'minutes': minutes if number(minutes) and minutes > 0 else None,
                                'used_percent': used if number(used) and 0 <= used <= 100 else None,
                                'resets_at': reset if number(reset) and reset > 0 else None})
        # Every snapshot with windows follows one shape; `main` names the bucket the member bar shows first.
        self.snapshot = {'updated': time.time(), 'windows': windows, 'main': 'codex'}
        self.stale = False

    def claude(self, info):
        # Only unifiedWindows carries per-window numbers (CLI 2.1.310 schema: utilization 0-1, may pass 1;
        # resetsAt epoch seconds). The top-level utilization names no window, so it is never shown as one.
        status = {'allowed': '可以使用', 'allowed_warning': '接近额度上限', 'rejected': '已达到额度上限'}.get(info.get('status'))
        unified = info.get('unifiedWindows')
        windows = []
        for key, minutes in (('five_hour', 300), ('seven_day', 10080)):
            window = unified.get(key) if isinstance(unified, dict) else None
            if not isinstance(window, dict):
                continue
            used, reset = window.get('utilization'), window.get('resetsAt')
            windows.append({'bucket': 'claude', 'minutes': minutes,
                            'used_percent': round(min(used, 1) * 100, 1) if number(used) and used >= 0 else None,
                            'resets_at': reset if number(reset) and reset > 0 else None})
        if not windows:  # events without windows (older CLI, status-only updates) keep the last numbers seen
            windows = self.snapshot.get('windows', [])
        reset = info.get('resetsAt')
        self.snapshot = {'updated': time.time(), 'windows': windows, 'main': 'claude',
                         'resets_at': reset if number(reset) and reset > 0 else None,
                         'message': status or '未提供额度状态'}
        self.stale = False

    def claude_usage(self, report):
        # get_usage uses percentages and ISO dates; stream events use fractions and epoch seconds.
        limits = report.get('rate_limits')
        if not isinstance(limits, dict):
            raise ValueError('命令行工具未提供套餐额度')
        windows = []
        for key, minutes in (('five_hour', 300), ('seven_day', 10080)):
            window = limits.get(key)
            if not isinstance(window, dict):
                continue
            used, reset = window.get('utilization'), window.get('resets_at')
            try:
                parsed = datetime.fromisoformat(reset) if isinstance(reset, str) else None
                reset = parsed.timestamp() if parsed and parsed.tzinfo else None
            except (ValueError, OverflowError, OSError):
                reset = None
            windows.append({'bucket': 'claude', 'minutes': minutes,
                            'used_percent': min(used, 100) if number(used) and used >= 0 else None,
                            'resets_at': reset if number(reset) and reset > 0 else None})
        if not windows:
            raise ValueError('命令行工具未提供套餐额度')
        self.snapshot = {'updated': time.time(), 'windows': windows, 'main': 'claude'}
        self.stale = False

    def subscription(self, member):
        """The startup poll launches one background query; later polls reuse it or retry failures."""
        if not self.lock.acquire(blocking=False):
            return dict(self.snapshot, refreshing=True)
        expired = any(w.get('resets_at') and w['resets_at'] <= time.time()
                      for w in self.snapshot.get('windows', []))
        if (not self.stale and not expired) or time.monotonic() - self.checked < 60:
            self.lock.release()
            return self.snapshot
        self.checked = time.monotonic()
        previous = self.snapshot
        def refresh():
            try:
                report = member.read_quota()
                # A chat may have delivered a newer snapshot while the startup query was running.
                if self.snapshot is previous:
                    if member.provider == 'codex':
                        if not isinstance(report, dict) or not (report.get('rateLimits') or report.get('rateLimitsByLimitId')):
                            raise ValueError('未提供套餐额度')
                        self.codex(report)
                    else:
                        self.claude_usage(report)
            except Exception:
                if self.snapshot is previous:
                    self.stale = True
                    self.snapshot = dict(previous, failed=True,
                                         message='额度查询失败，稍后自动重试；请检查连接或更新命令行工具')
            finally:
                self.lock.release()
        try:
            threading.Thread(target=refresh, daemon=True).start()
        except Exception:
            self.lock.release()
            raise
        return dict(self.snapshot, refreshing=self.lock.locked())

    def balance(self, member):
        if not self.lock.acquire(blocking=False):
            return dict(self.snapshot, refreshing=True)
        try:
            # Idle polls reuse the snapshot; a failure is retried after a minute, a fresh answer after a few seconds.
            if not self.stale or time.monotonic() - self.checked < (60 if self.snapshot.get('failed') else 5):
                return self.snapshot
            self.checked = time.monotonic()
            self.stale = False
            try:
                key = member.keys.load(member.member_id)
                if not key:
                    self.stale = True  # look again once a key is filled in
                    self.pending = None
                    self.snapshot = {'message': '未填密钥，无法查询余额'}
                    return self.snapshot
                # Fixed official host, no redirects, no request/response bodies in logs or exceptions.
                conn = http.client.HTTPSConnection('api.deepseek.com', timeout=8)
                try:
                    conn.request('GET', '/user/balance', headers={'Authorization': 'Bearer ' + key})
                    response = conn.getresponse()
                    if response.status != 200:
                        raise ValueError('查询失败')
                    raw = json.loads(response.read(65536))
                finally:
                    conn.close()
                balances = [{'currency': b['currency'], 'total': money(b['total_balance'])}
                            for b in raw['balance_infos'] if b['currency'] in ('CNY', 'USD')]
                if not balances or type(raw['is_available']) is not bool:
                    raise ValueError('余额格式不正确')
                reading = {'updated': time.time(), 'balances': balances, 'available': raw['is_available']}
                if self.spent_dry(reading):
                    self.stale = True  # ask once more before showing "used up"; the last reading stays on screen
                    self.snapshot = dict(self.snapshot, verifying=True)
                else:
                    self.snapshot = reading
            except Exception:
                self.stale = True
                # Never return a raw service error: it can contain account details or a credential.
                self.snapshot = dict(self.snapshot, message='余额查询失败，稍后自动重试', failed=True)
            return self.snapshot
        finally:
            self.lock.release()

    def spent_dry(self, reading):
        """A reading that says every currency is spent, right after one that said money was left, is asked again
        before it is shown: the service has answered 0 for an account that still had money (user 2026-11-23). The
        second all-spent answer is believed whatever numbers it carries; a reading with money in it is shown as it
        comes. The answers are not compared line by line: a service can write 0.00 as 0, reorder its currencies or
        keep drifting further into debt while the account really is spent, and demanding identical text would then
        hide the exhaustion for good (GPT review 2026-11-23)."""
        if any(positive(b) for b in reading['balances']):
            self.pending = None
            return False
        if not any(positive(b) for b in self.snapshot.get('balances') or []):
            self.pending = None  # nothing was said before; nothing to doubt
            return False
        if self.pending:  # an all-spent answer was already doubted: this is the second one, so it is believed
            self.pending = None
            return False
        self.pending = True
        return True


def _kind(connector):
    # Read connectors by their attributes, not their classes: this file sits below the connector layer.
    billing = getattr(connector, 'billing', None)
    if billing == 'api' and isinstance(getattr(connector, 'base_url', None), str):
        return 'api'
    if billing == 'subscription':
        return getattr(connector, 'provider', 'gpt')
    return None


def _deepseek_balance(connector):
    url = urllib.parse.urlsplit(connector.base_url)
    return url.scheme == 'https' and url.netloc == 'api.deepseek.com' and url.path.rstrip('/') in ('', '/v1')


def overview(chat):
    rows = []
    members = dict(getattr(chat, 'work_members', {}), **chat.members)
    codex = next((c for c in members.values() if _kind(c) == 'codex'), None)
    for member, connector in members.items():
        snapshot = {}
        kind = _kind(connector)
        if kind == 'api':
            if _deepseek_balance(connector):
                snapshot = connector.quota.balance(connector)
                note = '账户余额，所有空间共用；打开软件时查一次，之后每回答完一条再查一次。'
            else:
                note = '这个 API 服务未接入余额查询。'
        elif kind in ('codex', 'claude'):
            snapshot = connector.quota.subscription(connector)
            note = ('打开软件时后台查询，之后随正常调用更新；没有收到的额度显示未提供。' if connector.provider == 'codex'
                    else '打开软件时后台查询，之后随正常调用更新；5 小时和 7 天的已用比例来自 Claude 命令行，旧版命令行只给状态。')
        elif kind == 'gpt':
            snapshot = codex.quota.subscription(codex) if codex else {}
            note = '按你的同账号设置，共用 Codex 监控读数；这是 Codex 返回的额度，GPT 各模型的限额查不到。'
        else:
            note = '这家当前连接查不到实时剩余额度。'
        rows.append(dict(snapshot, member=member, label=chat.label(member), note=note,
                         billing=getattr(connector, 'billing', 'unknown'),
                         balance=shown(snapshot.get('balances') or [])))  # the one number the member bar shows
    return {'members': rows}


def _iso(stamp):
    if number(stamp):
        try:
            return datetime.fromtimestamp(stamp).astimezone().isoformat(timespec='seconds')
        except (ValueError, OverflowError, OSError):
            pass
    return None


def peek(chat, *, now=None):
    """Copy only the panel's fields from existing account snapshots. Never refresh a connector."""
    now = time.time() if now is None else now
    members = dict(getattr(chat, 'work_members', {}), **chat.members)
    codex = next((m for m, c in members.items() if _kind(c) == 'codex'), None)
    rows, snapshots = [], {}
    for member, connector in members.items():
        kind = _kind(connector)
        shared_from = codex if kind == 'gpt' else None
        source = shared_from or member
        supported = kind in ('codex', 'claude') or shared_from is not None or (
            kind == 'api' and _deepseek_balance(connector))
        if source not in snapshots:
            cached = getattr(members[source], 'quota', None) if supported else None
            snapshots[source] = cached.snapshot if cached is not None else {}
        snapshot = snapshots[source]
        updated, windows, balances = (snapshot.get(k) for k in ('updated', 'windows', 'balances'))
        updated_at = _iso(updated)
        if not supported:
            status = 'unsupported'
            note = ('这个 API 服务未接入余额查询。' if kind == 'api' else '这家当前连接查不到实时剩余额度。')
        elif updated_at is None:
            status, note = 'missing', '还没有读数'
        elif snapshot.get('failed'):
            status, note = 'failed', '额度查询失败，显示上一次成功的读数'
        elif now - updated > 15 * 60:
            status, note = 'stale', '读数已超过 15 分钟'
        elif any(number(reset := w.get('resets_at')) and reset <= now for w in windows or []):
            status, note = 'stale', '额度窗口已到重置时间'
        else:
            status, note = 'ok', ''
        if shared_from:
            note = '；'.join(part for part in (f'和 {chat.label(shared_from)} 共用同一个账户', note) if part)
        public_windows = None
        if windows is not None:
            public_windows = []
            for w in windows:
                bucket, minutes = w['bucket'], w['minutes']
                if bucket == snapshot.get('main'):
                    bucket = {300: '5h', 10080: '7d'}.get(minutes, bucket)
                public_windows.append({'bucket': bucket, 'minutes': minutes, 'used_percent': w['used_percent'],
                                       'resets_at': _iso(w.get('resets_at'))})
        rows.append({'member': member, 'label': chat.label(member), 'billing': getattr(connector, 'billing', 'unknown'),
                     'shared_from': shared_from, 'status': status, 'updated_at': updated_at, 'note': note,
                     'balances': [{'currency': b['currency'], 'total': b['total']} for b in balances]
                     if balances is not None else None,
                     'available': snapshot.get('available'), 'windows': public_windows})
    return rows
