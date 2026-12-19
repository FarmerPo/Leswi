"""Passing slips between the life area and the work group (roadmap 29; the rules in MEETING.md).

A companion in the life area may want something only the work group can make (a skill, a set of stickers). The slip
is handed over as it is: going, "要什么 / 找谁 / 怎样算完成" and her own "为什么想要"; coming back, "交了什么 / 怎么用".
The work side's brief is built here from the slip's own fields, and this module never opens a net.
When she goes over herself she goes as the whole of herself (user decision 2026-11-02 21:53, "我的事不是你们之间的禁区"):
her own page, mood and memory, and what she says is up to her. That visit is groupchat._visit (roadmap 35); the old
luggage() that held her to the persona and the slip was retired with it (tests/retired/visit_isolation_2026_11_03.py).

The meeting book (meet.json in the data folder) is neither side's memory. The life side reads "what I asked for,
has it come"; the work side reads an ordinary job. Neither reads the other's discussion.

The name is "slip" on purpose (user decision 2026-11-02): these rules are for handing slips across, not for a
future 3D room where both sides talk face to face. That one gets its own rules.
"""
import datetime
import json
import os
import pathlib
import re
import threading
import time

from . import companion
from .tags import outside_code

DAILY = companion.VISIT_LIMIT  # slips per companion per day, counted on disk so reopening Leswi does not reset it
GOING = {'需求': 300, '找谁': 40, '完成标准': 300}  # the request slip (companion.parse_visit_card)
BACK = {'交了什么': 300, '怎么用': 300}  # the delivery slip
BACK_CARD = outside_code(r'<交货单>(.*?)</交货单>', re.S)
# asked: waiting for the user's one yes; working: the yes was given, a job runs in the work group;
# delivered: the thing is in place (she may say so); told: she told the user; declined / failed: closed without it.
STATES = ('asked', 'working', 'delivered', 'told', 'declined', 'failed')
OPEN = ('asked', 'working')
NEXT = {'asked': {'working', 'declined'}, 'working': {'delivered', 'failed'}, 'delivered': {'told'},
        'told': set(), 'declined': set(), 'failed': set()}


WHY, WHY_MAX = companion.WHY, companion.WHY_MAX  # her own "为什么想要" line, optional, beside the three fields


def _slip_fields(slip):
    """The slip's own fields: the three, and her "为什么想要" line when she wrote one."""
    return {k: slip[k] for k in (*GOING, WHY) if isinstance(slip.get(k), str) and slip[k].strip()}


def read_request(reply, used_today):
    """A companion's reply -> the request slip (the three fields and her optional "为什么想要") or None.
    Parsing lives in companion.py."""
    card = companion.parse_visit_card(reply, used_today)
    return _slip_fields(card) if card else None


def _unique(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError('duplicate field')
        out[key] = value
    return out


def read_delivery(reply):
    """A work member's reply -> the delivery slip {"交了什么","怎么用"} or None: exactly one, exactly these fields."""
    if not isinstance(reply, str):
        return None
    cards = BACK_CARD.findall(reply)
    if len(cards) != 1:
        return None
    try:
        card = json.loads(cards[0], object_pairs_hook=_unique)
    except (ValueError, TypeError):
        return None
    if not isinstance(card, dict) or set(card) != set(BACK):
        return None
    if any(not isinstance(card[k], str) or not card[k].strip() or len(card[k].strip()) > n for k, n in BACK.items()):
        return None
    return {k: card[k].strip() for k in BACK}


def work_brief(entry, label):
    """What the work group gets: the slip's three fields and "生活区的某某", built from nothing else."""
    slip = entry['slip']
    return (f'[递单] 生活区的{label} 递来一张单子，下面是单子上的全部内容：\n'
            f'要什么：{slip["需求"]}\n想找谁：{slip["找谁"]}（只是参考，谁做照常排）\n怎样算完成：{slip["完成标准"]}\n'
            '单子以外的事这边不知道，也不要去生活区找。要装新依赖、跑安装命令或要更多权限的，交回"超出这张单子的范围"。\n'
            '做好后在回答里写一张交货单：<交货单>{"交了什么":"一句话","怎么用":"一句话"}</交货单>')


def life_view(entry):
    """What she sees: her own slip, how far it got, and what came back; never the work group's discussion."""
    out = {'id': entry['id'], 'slip': dict(entry['slip']), 'state': entry['state']}
    if entry.get('delivery'):
        out['delivery'] = dict(entry['delivery'])
    if entry.get('reason'):
        out['reason'] = entry['reason']
    return out


class Book:
    """The meeting book: one JSON file, written whole and replaced, guarded by a lock (two rooms share it)."""
    def __init__(self, file):
        self.file = pathlib.Path(file)
        self.lock = threading.RLock()

    def _load(self):
        try:
            data = json.loads(self.file.read_text(encoding='utf-8'))
        except FileNotFoundError:
            return {'slips': []}
        except (ValueError, UnicodeError) as error:
            raise ValueError('碰面簿无法读取，请先恢复文件；原文件未改动。') from error
        if not isinstance(data, dict) or not isinstance(data.get('slips'), list):
            raise ValueError('碰面簿格式不完整；原文件未改动。')
        return data

    def _save(self, data):
        self.file.parent.mkdir(parents=True, exist_ok=True)
        temp = self.file.with_name(self.file.name + '.tmp')
        temp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding='utf-8')
        os.replace(temp, self.file)

    @staticmethod
    def _day(now):
        return datetime.date.fromtimestamp(now).isoformat()

    def used_today(self, member, now=None):
        day = self._day(now if now is not None else time.time())
        with self.lock:
            return sum(1 for s in self._load()['slips'] if s['member'] == member and s['day'] == day)

    def ask(self, member, slip, now=None):
        """Write a new request slip; counted for the day at once (a declined one still used the day's quota).
        Returns the entry, or None when the day's slips are used up or the slip is not the three fields (and her
        optional "为什么想要")."""
        now = now if now is not None else time.time()
        if not isinstance(slip, dict) or not set(GOING) <= set(slip) <= set(GOING) | {WHY} or any(
                not isinstance(slip[k], str) or not slip[k].strip() or len(slip[k].strip()) > n for k, n in GOING.items()):
            return None
        if WHY in slip and (not isinstance(slip[WHY], str) or len(slip[WHY].strip()) > WHY_MAX):
            return None
        with self.lock:
            data = self._load()
            day = self._day(now)
            if sum(1 for s in data['slips'] if s['member'] == member and s['day'] == day) >= DAILY:
                return None
            entry = {'id': max((s['id'] for s in data['slips']), default=0) + 1, 'member': member, 'day': day,
                     'created': now, 'slip': {k: v.strip() for k, v in _slip_fields(slip).items()}, 'state': 'asked'}
            data['slips'].append(entry)
            self._save(data)
            return dict(entry)

    def get(self, sid):
        with self.lock:
            return next((dict(s) for s in self._load()['slips'] if s['id'] == sid), None)

    def of(self, member):
        """Her slips, newest last, as she may see them."""
        with self.lock:
            return [life_view(s) for s in self._load()['slips'] if s['member'] == member]

    def open(self):
        with self.lock:
            return [dict(s) for s in self._load()['slips'] if s['state'] in OPEN]

    def move(self, sid, state, **fields):
        """One step forward (NEXT). The same step again returns False and changes nothing, so a retry after
        reopening Leswi does not deliver twice; a step out of order raises."""
        if state not in STATES:
            raise ValueError('没有这个状态：' + str(state))
        with self.lock:
            data = self._load()
            entry = next((s for s in data['slips'] if s['id'] == sid), None)
            if entry is None:
                raise KeyError('没有这张单子。')
            if entry['state'] == state:
                return False
            if state not in NEXT[entry['state']]:
                raise ValueError(f'单子现在是"{entry["state"]}"，不能直接变成"{state}"。')
            if state == 'delivered':
                delivery = fields.get('delivery')
                if (not isinstance(delivery, dict) or set(delivery) != set(BACK) or any(
                        not isinstance(delivery[k], str) or not delivery[k].strip() or len(delivery[k].strip()) > n
                        for k, n in BACK.items())):
                    raise ValueError('交货要有交货单（交了什么、怎么用）。')
                entry['delivery'] = {k: delivery[k].strip() for k in BACK}
            for key in ('task', 'reason'):
                if key in fields:
                    entry[key] = fields[key]
            entry['state'], entry[state + '_at'] = state, time.time()
            self._save(data)
            return True
