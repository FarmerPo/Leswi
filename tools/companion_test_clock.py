"""Wall clock controls for the isolated, opt-in companion stress-test process."""
import datetime
import importlib
import json
import math
import os
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace


# Leave system time, TLS, model processes and real-time waits alone.
CLOCK_MODULES = (
    'chapters', 'chat_import', 'companion', 'groupchat', 'life', 'life_chapters',
    'life_delivery', 'life_experiences', 'life_photos', 'net', 'own', 'prompt',
    'rounds', 'routing', 'web_spaces',
)


class Clock:
    def __init__(self, path):
        from tools.start_blank_leswi import _no_links

        self.path = path
        _no_links(path)
        self.lock = threading.Lock()
        self.offset = float(path.read_text(encoding='utf-8')) if path.is_file() else 0
        if not math.isfinite(self.offset) or self.offset < 0:
            raise ValueError('测试时钟文件无效。')

    def now(self):
        return time.time() + self.offset

    def advance(self, at):
        with self.lock:
            if (type(at) not in (int, float) or not self.now() < at <= self.now() + 14 * 86400):
                raise ValueError('测试时钟只能向前快进，每次最多 14 天。')
            offset = at - time.time()
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=self.path.parent,
                                             prefix='.stress-clock-', delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(str(offset))
            try:
                temporary.replace(self.path)
            finally:
                temporary.unlink(missing_ok=True)
            self.offset = offset

    def install_wall_time(self):
        clock = self

        class VirtualDate(datetime.date):
            @classmethod
            def today(cls):
                return datetime.date.fromtimestamp(clock.now())

        class VirtualDateTime(datetime.datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime.datetime.fromtimestamp(clock.now(), tz)

        def localtime(at=None):
            return time.localtime(clock.now() if at is None else at)

        wall_time = SimpleNamespace(**(vars(time) | {'time': self.now, 'localtime': localtime}))
        wall_datetime = SimpleNamespace(**(vars(datetime) | {'datetime': VirtualDateTime, 'date': VirtualDate}))
        for name in CLOCK_MODULES:
            module = importlib.import_module('memorynet.' + name)
            if getattr(module, 'time', None) is time:
                module.time = wall_time
            if getattr(module, 'datetime', None) is datetime:
                module.datetime = wall_datetime


def install(web, data):
    from memorynet import (
        chat_import, companion_rhythm, life_experiences, original_profile, own, paths, web_guide, web_import,
    )
    from memorynet.accounting import Accounting
    from tools.start_blank_leswi import COMPANION_TEST, _no_links

    data = Path(data)
    _no_links(data)
    if (data != paths.APP_DATA or data != data.resolve()
            or data.parts[-3:] != ('local', 'AIWorkbench', 'MemoryNet-new')
            or data.parents[2].name != COMPANION_TEST):
        raise ValueError('测试时钟只能用在独立的陪伴测试副本。')
    clock = Clock(data / 'companion-stress-clock.txt')
    original_action = web.WebApp.window_action
    tick_lock = threading.Lock()
    latest_turns = {}
    latest_diaries = {}
    original_send = Accounting.send

    def send(account, connector, prompt, *args, **kwargs):
        if '请用自己的口吻写今天的一篇日记' in prompt and not getattr(prompt, 'life_parts', None):
            result = original_send(account, connector, prompt, *args, **kwargs)
            latest_diaries[account.member] = {'prompt': str(prompt), 'reply': str(result)}
            return result
        if not getattr(prompt, 'life_parts', None) or not prompt.mark:
            return original_send(account, connector, prompt, *args, **kwargs)
        key = getattr(account.net, 'own_space', ''), account.member
        trace = latest_turns.get(key)
        if trace is None or trace['turn'] != account.turn:
            trace = latest_turns[key] = {'turn': account.turn, 'user': prompt.user,
                                         'opening': prompt.opening, 'replies': []}
        result = original_send(account, connector, prompt, *args, **kwargs)
        trace['replies'].append(str(result))
        return result

    def evidence(room, member):
        day = datetime.date.fromtimestamp(clock.now()).isoformat()
        with room.pulse.lock:
            pulse = room.pulse.chat(room.space_id)
            relation = pulse.get('relationships', {}).get(member, {})
            pacing = {key: relation.get(key) for key in ('score', 'sulk', 'unanswered', 'quiet_checks', 'next_ping')}
            pacing['last_considered'] = pulse.get('last_considered')
            latest = pulse.get('last_ping', {}).get('time')
        job = room.net.life_delivery_job()
        with room.net.own.lock:
            personal, diary = life_experiences.personal_material(room.net.own.db, member, day, space=room.space_id)
        return {'day': day, 'pacing': pacing, 'last_ping': latest,
                'pending': {key: job[key] for key in ('original', 'shown', 'due')}
                | {'count': len(job['parts']), 'reason': job.get('reason')} if job else None,
                'identity': own.identity_snapshot(room.net, member)[0], 'diary': diary,
                'experiences': list(personal.values()), 'day_story': own.day_story(room.net, member, day)}

    def action(app, name, body):
        if name != 'companion_test_clock' or not app.companion_test:
            return original_action(app, name, body)
        verb = body.get('do')
        with tick_lock:
            if verb == 'advance':
                if app.anyone_busy():
                    raise ValueError('请等测试回复结束再快进。')
                clock.advance(body.get('at'))
            elif verb == 'outreach':
                return {'reason': app.view.companion_tick()}
            elif verb == 'reopen':
                if app.anyone_busy():
                    raise ValueError('请等测试模型调用结束再重新打开。')
                web_guide.restart(app)
            elif verb == 'model':
                prompt = body.get('prompt')
                if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 32000:
                    raise ValueError('测试提示太长或为空。')
                with app.request_space(body.get('space')) as room:
                    helper = web_import._helper(app, room)
                    if not helper:
                        raise ValueError('请先在测试副本连接一位成员。')
                    return {'text': chat_import.Imports.send(room.net, *helper, prompt, text_only=True)}
            elif verb in ('evidence', 'relationship', 'turn_trace', 'diary_trace', 'clear_test_identity'):
                with app.request_space(body.get('space')) as room:
                    member = body.get('member')
                    if room.space().get('life') != 'single' or room.space().get('members') != [member]:
                        raise ValueError('请先打开要观察的陪伴单聊。')
                    if verb == 'turn_trace':
                        return latest_turns.get((room.space_id, member), {})
                    if verb == 'diary_trace':
                        return latest_diaries.get(member, {})
                    if verb == 'clear_test_identity':
                        snapshot = own.identity_snapshot(room.net, member)
                        return {'previous': snapshot[0], 'cleared': bool(own.save_identity(room.net, member, '', snapshot))}
                    if verb == 'relationship':
                        state = body.get('state')
                        if state not in ('new', 'friend', 'lover', 'close', 'sulk', 'settled') or app.anyone_busy():
                            raise ValueError('请等回复结束，再设置测试的关系状态。')
                        now = clock.now()
                        with room.pulse.lock:
                            data = companion_rhythm.state(room.pulse, room.space_id, member)
                            if state in ('new', 'friend', 'lover', 'close'):
                                relation, score = {'new': ('', 24), 'friend': ('朋友', 43),
                                                   'lover': ('恋人', 84), 'close': ('', 80)}[state]
                                room.pulse.relationship(member, relation)
                                data.update(score=score, recent=[now])
                                data.pop('sulk', None)
                            else:
                                change = '闹别扭' if state == 'sulk' else '被哄好'
                                companion_rhythm.update(room.pulse, room.space_id, member, now, change,
                                                         '测试对话里的失约' if state == 'sulk' else '')
                            room.pulse._save()
                        if state in ('new', 'friend', 'lover'):
                            store = own.of(room.net)
                            with store.lock:
                                row = store.db.execute('SELECT settings FROM original_profile_creation WHERE member=?',
                                                       (member,)).fetchone()
                                if row:
                                    settings = json.loads(row[0])
                                    if settings.get('resume', {}).get('from'):
                                        settings['resume']['from'] = {
                                            'new': '刚认识，彼此还不熟',
                                            'friend': '现在是朋友，双方没有恋爱关系',
                                            'lover': '双方已经确认是恋人',
                                        }[state]
                                        original_profile.save_creation_settings(store.db, member, settings)
                    return evidence(room, member)
            elif verb != 'read':
                raise ValueError('找不到这个测试时钟操作。')
        return {'now': clock.now(), 'pid': os.getpid(), 'busy': app.anyone_busy(),
                'features': app.view.pulse.features(), 'helper': bool(web_import._helper(app, app.view))}

    clock.install_wall_time()
    Accounting.send = send
    web.WebApp.window_action = action
