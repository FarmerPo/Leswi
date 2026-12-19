"""Durable home wake delivery, keyed to the source work network."""
import inspect
import json
import time
import uuid

from . import homeuser
from .chapters import HOME_INPUT
from .secret_scrub import scrub

WAKE_REASONS = ('completed', 'failed', 'interrupted', 'result_unknown', 'time_due', 'addressed')


def call_wake(callback, member, reason, gen, space=None):
    if space is not None:
        try:
            inspect.signature(callback).bind(member, reason, gen, space=space)
        except TypeError:
            pass
        else:
            callback(member, reason, gen, space=space)
            return
    """Keep two-argument receipt observers working; engine callbacks always receive the generation."""
    try:
        inspect.signature(callback).bind(member, reason, gen)
    except TypeError:
        callback(member, reason)
    else:
        callback(member, reason, gen)


class HomeWakes:
    def _wake_event(self, member, reason, source, result, route_id, dedupe_key, gen=0, epoch=None, auto_ready=True, *, space=None):
        state = self.automation()
        epoch = state['epoch'] if epoch is None else epoch
        if state['paused'] and epoch == state['epoch']:
            epoch = -1  # Manual delivery only: resuming must not replay events raised while paused.
        if space is None:
            space = self.space_of(member, 'home_work' if reason == 'time_due' else 'home_presence')
        source = {key: scrub(value) for key, value in source.items()}
        self.ledger.execute('INSERT OR IGNORE INTO wake_events VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                            (uuid.uuid4().hex, member, reason, json.dumps(source, ensure_ascii=False), scrub(result),
                             route_id, dedupe_key, 'pending', time.time(), gen,
                             epoch, None, int(auto_ready), space))
        return self.ledger.execute('SELECT wake_event_id FROM wake_events WHERE member_id=? AND route_id=? AND dedupe_key=?',
                                   (member, route_id, dedupe_key)).fetchone()[0]

    def wake_event(self, member, reason, source, result, route_id, dedupe_key, dispatch=True):
        """Persist a sourced event; callers supply stable source keys, never a time-based member quota."""
        if reason not in WAKE_REASONS or not route_id or not dedupe_key or not isinstance(source, dict):
            raise ValueError('叫醒事件缺少有效原因、来源或去重依据。')
        with self.lock:
            with self.ledger:
                event_id = self._wake_event(member, reason, source, result, route_id, dedupe_key)
            if dispatch:
                self.dispatch_wakes(member)
            return event_id

    def wake_events(self, member):
        with self.lock:
            self.reconcile_delivery(member)
            keys = ('wake_event_id', 'reason', 'source', 'result', 'route_id', 'dedupe_key', 'status', 'wake_batch_id')
            rows = self.ledger.execute('SELECT ' + ','.join(keys) + ' FROM wake_events WHERE member_id=? ORDER BY rowid', (member,))
            events = [dict(zip(keys, r), member_id=member) for r in rows]
            for event in events:
                event['source'] = json.loads(event['source'])
            return events

    def dispatch_wakes(self, member):
        """One outstanding callback per member; no guessed merge window. Input writing acknowledges delivery."""
        with self.lock:
            for (space,) in self.ledger.execute(
                    'SELECT DISTINCT space FROM wake_deliveries WHERE member_id=? AND input_original IS NULL', (member,)):
                if self.own_root is None or space in self.work_spaces():
                    self.reconcile_delivery(member, space)
            if member in self.desks or self.ledger.execute("SELECT 1 FROM wake_events WHERE member_id=? AND status='pending' "
                                   'AND wake_batch_id IS NOT NULL AND epoch=?', (member, self.automation()['epoch'])).fetchone():
                return False
            # (epoch -1: kept for her next waking by hand, never sent by itself -- while paused, or from before a closing)
            rows = self.ledger.execute("SELECT result,gen,epoch,route_id,source,space FROM wake_events WHERE member_id=? "
                                       "AND status='pending' AND auto_ready=1 AND epoch!=-1", (member,)).fetchall()
            eligible = [r for r in rows if (self.own_root is None or r[5] in self.work_spaces()) and self.allow_wake(member, r[1], r[2])]
            if not eligible:
                return False
            space = eligible[0][5]
            eligible = [r[:5] for r in eligible if r[5] == space]
            with self.ledger:
                self.ledger.execute("UPDATE wake_events SET wake_batch_id=? WHERE member_id=? AND status='pending' "
                                    'AND epoch=? AND auto_ready=1 AND space=?',
                                    (uuid.uuid4().hex, member, self.automation()['epoch'], space))
            call_wake(self.wake, member, homeuser.reason(eligible), max(r[1] for r in eligible), space)
            return True

    def release_page_wakes(self, page):
        """C calls after its stability check; this does not resume a user-paused route or retry execution."""
        with self.lock:
            members = set()
            with self.ledger:
                for event, member, source in self.ledger.execute("SELECT wake_event_id,member_id,source FROM wake_events "
                                                                 "WHERE route_id='body' AND status='pending' AND auto_ready=0").fetchall():
                    command = json.loads(source).get('command_id')
                    row = self.ledger.execute('SELECT page FROM commands WHERE id=?', (command,)).fetchone()
                    if row and row[0] == page:
                        self.ledger.execute('UPDATE wake_events SET auto_ready=1 WHERE wake_event_id=?', (event,))
                        members.add(member)
            for member in sorted(members):
                self.dispatch_wakes(member)
            return sorted(members)

    def reconcile_delivery(self, member, space=None):
        """Recover the ledger acknowledgement from the immutable home input, including after a crash."""
        with self.lock:
            space = self.space_of(member) if space is None else space
            net = self.net(member, space)
            with net.lock:
                for batch, floor in self.ledger.execute('SELECT batch_id,original_floor FROM wake_deliveries '
                                                             'WHERE member_id=? AND input_original IS NULL AND space=?', (member, space)).fetchall():
                    row = net.db.execute('SELECT id FROM originals WHERE id>? AND speaker=? AND member=? AND session=? ORDER BY id LIMIT 1',
                                          (floor, 'user', HOME_INPUT, 'home-wake:' + batch)).fetchone()
                    if row:
                        with self.ledger:
                            self.ledger.execute('UPDATE wake_deliveries SET input_original=? WHERE batch_id=?', (row[0], batch))
                            self.ledger.execute("UPDATE wake_events SET status='delivered' WHERE wake_batch_id=? AND status='pending'", (batch,))

    def record_input(self, member, text, batch_id=None):
        """Write the exact delivery identity into the durable original before acknowledging the ledger."""
        with self.lock:
            net = self.net(member)
            with net.lock:
                if batch_id is not None:
                    row = self.ledger.execute('SELECT text,input_original FROM wake_deliveries WHERE member_id=? AND batch_id=? AND space=?',
                                               (member, batch_id, self.space_of(member))).fetchone()
                    if not row or row[1] is not None or not row[0] or row[0] not in text:
                        raise ValueError('叫醒输入与待交付批次不匹配。')
                original = net.record('user', text, member=HOME_INPUT, session='home-wake:' + batch_id if batch_id else '')
                self.reconcile_delivery(member)
                return original

    def recover_startup_wakes(self):
        with self.lock, self.ledger:
            pairs = self.ledger.execute("SELECT DISTINCT member_id,space FROM wake_events "
                                        "WHERE status='pending' AND wake_batch_id IS NOT NULL").fetchall()
            valid = self.work_spaces()
            for member, space in pairs:
                if self.own_root is not None and space not in valid:
                    continue
                self.reconcile_delivery(member, space)
                self.ledger.execute("UPDATE wake_events SET wake_batch_id=NULL WHERE member_id=? AND space=? "
                                    "AND status='pending'", (member, space))

    def recover_wakes(self, member, space=None):
        """Explicit recovery after the old queue is stopped; never blindly replay an in-flight callback."""
        with self.lock:
            spaces = self.ledger.execute('SELECT DISTINCT space FROM wake_deliveries WHERE member_id=?', (member,)).fetchall()
            for (space,) in spaces:
                if self.own_root is None or space in self.work_spaces():
                    self.reconcile_delivery(member, space)
            with self.ledger:
                self.ledger.execute("UPDATE wake_events SET wake_batch_id=NULL WHERE member_id=? AND status='pending'"
                                    " AND space=?",
                                    (member, self.space_of(member) if space is None else space))
            return self.dispatch_wakes(member)
