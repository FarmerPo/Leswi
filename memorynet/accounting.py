"""One connection entry and one owner for a round's usage, statistics and errors."""
import datetime
import json
import time
import urllib.parse

from . import layers, usage_ledger, progress, request_trace
from .members import LOCAL_HOSTS
from .model_choices import effort


def undo_correction(net, turn):
    with net.lock:
        net.db.execute('UPDATE round_stats SET corrected=0 WHERE turn=? AND corrected=1', (turn,))


def branch_source(connector):
    # Do not keep a live session or a credential in a retry snapshot.
    from weakref import ref
    return ref(connector), getattr(connector, 'base_url', None), getattr(connector, 'model', None)


def same_source(source, connector):
    return (source[0]() is connector and source[1] == getattr(connector, 'base_url', None)
            and source[2] == getattr(connector, 'model', None))


class Accounting:
    first_receipt = None

    def __init__(self, net, member, kind):
        self.net, self.member, self.kind = net, member, kind
        self.turn = getattr(net, 'turn', None)
        self.prompt_requests = []
        self.prompt_basis = 'request'
        self.reply_model = self.reply_effort = None
        current = progress.CURRENT.get()
        self.execution = current[2] if current and current[:2] == (net, member) else None

    def send(self, connector, prompt, cancelled=None, *, retry=False, **options):
        """Connectors report actual requests, including failed ones; never invent a receipt on return/raise.
        A connector may report several requests (tools/retries), so each callback remains a separate row.
        net=None is an unrecorded standalone call, such as the avatar helper outside a chat.
        """
        base = getattr(connector, 'base', connector)
        if getattr(prompt, 'life_parts', None) is not None:
            if getattr(base, 'reports_prompt_sizes', False):
                options['prompt_count'] = self.prompt_requests.append
            else:
                self.prompt_basis = 'assembled'
                prompt = prompt.fit_life()
                self.prompt_requests.append(prompt.prompt_sizes())
        billing = getattr(base, 'billing', None)
        if (self.net is not None and billing in usage_ledger.BILLINGS
                and urllib.parse.urlsplit(getattr(base, 'base_url', '')).hostname not in LOCAL_HOSTS):
            def record(receipt, model, sent=None, at=None, request_id=None):
                if self.first_receipt is not None:
                    self.first_receipt.set()  # No scheduler lock inside a provider callback.
                self.reply_model = model or sent
                self.reply_effort = effort(base)
                try:
                    done = datetime.datetime.now().astimezone().isoformat(timespec='seconds')
                    with self.net.lock:
                        if not getattr(self.net, 'usage_ready', False):
                            usage_ledger.ensure(self.net.db)
                            self.net.usage_ready = True
                        row_id = usage_ledger.record(self.net.db, self.member, billing, receipt, model=sent or model, served=model,
                                                     kind=self.kind, turn=self.turn, retry=retry, at=at, done=done if at else None)
                        if request_id:
                            self.net.db.execute('UPDATE usage_request_hashes SET usage_id=? WHERE id=?', (row_id, request_id))
                        if self.execution:
                            row = progress.get(self.net, self.execution)
                            ids = json.loads(row['metadata']).get('usage_ids', [])
                            progress.metadata(self.net, self.execution, usage_ids=ids + [row_id])
                except Exception:
                    pass  # A ledger write failure never stops the answer.
            def for_request(data):
                with self.net.lock:
                    key = request_trace.store(self.net.db, self.member, self.kind, self.turn, self.execution, data)
                return lambda receipt, model, sent=None, at=None: record(receipt, model, sent, at, request_id=key)
            record.for_request = for_request
            options['usage'] = record
        # Interjections reach only the member they were written to, never another call made inside her round.
        inbox = progress.INBOX.get()
        token = progress.INBOX.set(inbox if self.execution and getattr(inbox, 'eid', None) == self.execution else None)
        try:
            return connector.send(prompt, cancelled, **options)
        finally:
            progress.INBOX.reset(token)

    @property
    def prompt_details(self):
        if not self.prompt_requests:
            return None
        sizes = [sum(parts.values()) for parts in self.prompt_requests]
        peak = max(range(len(sizes)), key=sizes.__getitem__)
        return {'requests': len(sizes), 'total': sum(sizes), 'parts': self.prompt_requests[peak], 'basis': self.prompt_basis,
                'budget': layers.LIFE_PROMPT_BUDGET}

    def error(self, stage, attempt, retried, exc):
        with self.net.lock:
            self.net.db.execute('INSERT INTO errors(created, turn, member, stage, attempt, retried, text) VALUES(?,?,?,?,?,?,?)',
                                (time.strftime('%Y-%m-%d %H:%M:%S'), self.turn, self.member, stage, attempt, int(retried), str(exc)[:4000]))

    def stats(self, stats, recent_size, memory_chars, kind):
        if self.execution:
            progress.metadata(self.net, self.execution, accounting_kind=kind, seconds=stats['seconds'],
                              ok='error' not in stats, fetches=stats.get('fetches', 0))
        settings = {k: self.net.setting(k) for k in self.net.DEFAULTS}
        with self.net.lock:
            self.net.db.execute('INSERT OR REPLACE INTO round_stats(turn, member, recent_count, recent_chars, memory_chars, prompt_chars, '
                                'sent_chars, seconds, fetches, ok, corrected, settings, limit_hits, at, kind, execution) VALUES(?,?,?,?,?,?,?,?,?,?,NULL,?,?,?,?,?)',
                                (self.turn, self.member, recent_size['count'], recent_size['chars'], memory_chars,
                                 stats['prompt_chars'], stats['sent_chars'], round(stats['seconds'], 3), stats['fetches'],
                                 int('error' not in stats), json.dumps(settings), stats.get('limit_hits', 0),
                                 datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds'), kind, self.execution or ''))


def branch_usage(net, summary):
    """Read actual receipts linked to these executions, never infer cost from the turn or prompt length."""
    with net.lock:
        row = progress.get(net, summary)
        batch = json.loads(row['metadata']).get('parallel_batch') if row else None
        if not batch:
            return None
        groups, missing, seen = {}, [], set()
        for role, eid in batch:
            record = progress.get(net, eid)
            ids = json.loads(record['metadata']).get('usage_ids', []) if record else []
            if not ids:
                missing.append(eid)
            for uid in ids:
                if uid in seen:
                    continue
                seen.add(uid)
                receipt = net.db.execute('SELECT billing,currency,hit,miss,output,amount,receipt FROM usage_ledger '
                                         'WHERE id=? AND member=?', (uid, row['member'])).fetchone()
                if not receipt:
                    missing.append(eid)
                    continue
                key = (role, receipt['billing'], receipt['currency'])
                g = groups.setdefault(key, dict(role=role, billing=key[1], currency=key[2], rows=[]))
                g['rows'].append(uid)
                counts = dict(receipt)
                counts.update(usage_ledger.cache_breakdown(receipt['receipt']))
                for field in ('hit', 'miss', 'output', 'amount', 'cache_write', 'plain_miss'):
                    before = g.get(field, 0)
                    g[field] = None if before is None or counts[field] is None else before + counts[field]
        return dict(groups=list(groups.values()), missing=missing)
