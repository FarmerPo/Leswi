"""Slips between the life area and the work group, the goods coming back, and a visit."""
import contextlib
import copy
import hashlib
import json
import pathlib
import re
import shutil
import threading
import time
import uuid

from . import chapters, companion, meet
from . import skills as skill_blocks
from .accounting import Accounting
from .life import LifeGone
from .notes import hide_internals, split_notes, split_used
from .prompt import AT_WORK, VISIT
from .rounds import CANNOT
from .tags import outside_code

GOODS_STICKER = outside_code(r'<交表情>(.*?)</交表情>', re.S)

GOODS_HOW = ('东西怎么交：技能写 <新技能>{"名称":"","说明":"一句话","内容":"完整做法"}</新技能>，只会装进她生活区的技能库，'
             '工作区的技能库里不会有；表情先做成 PNG 放进项目里，每张写 <交表情>{"名称":"两三个字","文件":"项目里的相对路径"}</交表情>。'
             '这些和交货单写在同一个回答里；这一轮顺利做完，软件就送回去，她自己告诉用户。')

CANNOT_HOW = ('这张单子超出范围（要装新依赖、跑安装命令、要更多权限，或者根本做不了）就不做，交回：'
              '<做不了>{"原因":"一句话"}</做不了>。')

GOODS_STICKERS = 12  # stickers in one slip at most

VISIT_LINES = 6       # about six lines in one visit, everyone together, her thanks included

VISIT_QUESTIONS = 2   # the one doing it may ask her twice

ASK_HER = outside_code(r'<问她>(.*?)</问她>', re.S)

VISIT_STEPS = {
    '打招呼': '{doer} 接了你的单子。打个招呼，用你自己的话把想要的说一遍，一两句就好。',
    '回答': '{doer} 刚问了你一句（见上面最后一句）。你自己判断怎么答、说多少；不知道的就说不知道，不要编。',
    '道谢': '东西做好了，交了什么：{what}。道个谢，说一声你带回生活区了，一两句就好。',
}

GOODS_PNG_BYTES = 2 * 1024 * 1024

class SlipsMixin:
    def _slips_left(self, member):
        try:
            return max(0, meet.DAILY - self.meetings.used_today(member))
        except ValueError:  # a damaged meeting book is kept as it is and takes no new slips (meet.Book._load)
            return 0

    def _take_slip(self, member, shown):
        """Her <来访请求> -> (her answer without it, the card for the user or None). The slip is written into the
        meeting book (counted for the day at once); nothing goes to the work group before the user's 确定."""
        if not companion.VISIT_CARD.search(shown):
            return shown, None
        rest = companion.VISIT_CARD.sub('', shown).strip()
        if self.in_life() and self.space().get('life') == 'group':
            return rest, None
        try:
            used = self.meetings.used_today(member)
            slip = meet.read_request(shown, used)
            entry = self.meetings.ask(member, slip) if slip else None
        except ValueError as exc:  # damaged book: kept untouched, nothing new written
            used, entry, problem = 0, None, str(exc)
        else:
            problem = ('今天能递的 3 张单子已经用完了，明天再递。' if used >= meet.DAILY else
                       '单子要正好一张、只写"需求""找谁""完成标准"三栏，每栏不能空、不能太长。')
        if entry is None:
            self.on_event('notice', {'text': f'{self.label(member)} 想递给工作群的单子没有递出：{problem}'})
            self.keep_notice(f'我想递给工作群的单子没有递出：{problem}', 'notice', member)
            return rest, None
        return rest, self.slip_card(entry)

    def slip_card(self, entry):
        """What the card shows: the three fields exactly as they will be sent, what it costs, where the thing goes."""
        return {'id': entry['id'], 'member': entry['member'], 'label': self.label(entry['member']),
                'slip': {k: entry['slip'][k] for k in meet.GOING}, 'cost': companion.SLIP_COST,
                'where': companion.SLIP_WHERE, 'left': self._slips_left(entry['member'])}

    def slip_requests(self):
        """Cards still waiting for the user, kept on disk: they are there again after reopening Leswi."""
        chat = self.space()
        if chat.get('life') == 'group':
            return []
        roster = chat.get('members')
        try:
            return [self.slip_card(e) for e in self.meetings.open()
                    if e['state'] == 'asked' and (roster is None or e['member'] in roster)]
        except ValueError:
            return []

    def _work_room(self):
        """The room with a work space open: this one, or the other one when this is the life area."""
        if not self.in_life():
            return self
        return self.sibling if self.sibling and not self.sibling.in_life() else None

    def _slip_doer(self, wanted):
        """Who does it: a member who may change files. 找谁 is only taken as a wish (MEETING.md rule 4): the member it
        names does it when she can. No second member reviews it (user 2026-11-06)."""
        able = [m for m in self.members if m in self.enabled and getattr(self.members[m], 'can_change_files', False)]
        wish = self.member_key(wanted)
        doer = wish if wish in able else next(iter(able), None)
        if not doer:
            raise RuntimeError('工作区里现在没有能改文件的成员来做，单子先留着。')
        return doer

    def _slip_mark(self, sid, **fields):
        """Fields of the slip kept in the meeting book beside its state (meet.Book.move keeps only task and reason)."""
        book = self.meetings
        with book.lock:
            data = book._load()
            entry = next((s for s in data['slips'] if s['id'] == sid), None)
            if entry is None:
                raise KeyError('没有这张单子。')
            entry.update(fields)
            book._save(data)

    def _edit_slip(self, sid, slip):
        """改一下再送: the user's own wording replaces hers, checked like hers (three fields, not empty, not too long).
        Written into the meeting book under its lock (meet.Book keeps no edit of its own)."""
        if (not isinstance(slip, dict) or set(slip) != set(meet.GOING) or any(
                not isinstance(slip[k], str) or not slip[k].strip() or len(slip[k].strip()) > n for k, n in meet.GOING.items())):
            raise ValueError('单子只能改这三栏：需求、找谁、完成标准，每栏不能空、不能太长。')
        book = self.meetings
        with book.lock:
            data = book._load()
            entry = next((s for s in data['slips'] if s['id'] == sid), None)
            if entry is None or entry['state'] != 'asked':
                raise ValueError('这张单子已经处理过了。')
            entry['slip'] = {k: slip[k].strip() for k in meet.GOING}
            entry['edited'] = True
            book._save(data)
            return dict(entry)

    def answer_slip(self, sid, accept, slip=None):
        """The user's one answer on her card. 不送: closed, nothing crosses. 确定 (with the user's edits, if any): the
        doer's own change round on the slip starts in the work group, under the usual permission rules (maximum
        permissions: at once; otherwise the usual card). No roadmap task and no second member reviewing it
        (user 2026-11-06)."""
        with contextlib.ExitStack() as holds:
            # Select and hold the work room before it can switch. Take the holds before the meeting book lock.
            with self.life_lock:
                holds.enter_context(self._holding_space())
                work = self._work_room() if accept else None
                if work is not None and work is not self:
                    holds.enter_context(work._holding_space())
            with self.meetings.lock:
                entry = self.meetings.get(sid)
                if entry is None or entry['state'] != 'asked':
                    raise ValueError('这张单子已经处理过了。')
                if not accept:
                    self.meetings.move(sid, 'declined', reason='用户没有送出')
                    self.on_event('notice', {'text': f"{self.label(entry['member'])} 的单子没有送出，工作群不会知道。"})
                    return {'state': 'declined'}
                if work is None:
                    raise RuntimeError('工作区没有打开，单子先留着，打开工作区后再点确定。')
                folder = work.project()
                if not folder:
                    raise RuntimeError('工作区还没选项目，单子先留着，在输入框旁选好项目后再点确定。')
                if slip is not None:
                    entry = self._edit_slip(sid, slip)
                doer = work._slip_doer(entry['slip']['找谁'])
                label = self.label(entry['member'])
                self.meetings.move(sid, 'working')
                self._slip_mark(sid, doer=doer, project=folder, work_space=work.space_id)
            self.on_event('notice', {'text': f'{label} 的单子送到工作群了：{work.label(doer)} 来做。'})
            work._start_slip(self.meetings.get(sid), doer, folder)
            return {'state': 'working', 'doer': doer}

    def _start_slip(self, entry, doer, folder):
        """The doer's normal change round with the slip's own words (meet.work_brief) and nothing else."""
        # The 确定 was given in the life area, so the work space may have no message of the user's to start from:
        # its members catch up from what is there now (never the life chat, which is another net).
        with self.net.lock:
            since = self.net.db.execute('SELECT COALESCE(MAX(id), 0) FROM originals').fetchone()[0]
        label = self.label(entry['member'])
        text = meet.work_brief(entry, label) + '\n' + GOODS_HOW + '\n' + CANNOT_HOW
        what = f"照生活区的{label}递来的单子做：{entry['slip']['需求']}"[:300]
        job = {'ticket': (doer, None), 'needs': [], 'project': folder, 'slip': entry['id'],
               'done': threading.Event(), 'stopped': threading.Event(), 'ok': False}
        with self.busy_lock:
            self.assignment_jobs.append(job)
            self.claim_queue.append(job['ticket'])
        try:
            with self.pinned(folder):
                self._offer_build(doer, what, text, since, job=job)
        except Exception as exc:
            job['reason'] = str(exc)
            self._finish_assignment(job)
            raise

    def _slip_done(self, job):
        """The slip's round is over: done well, its goods go home; otherwise the slip is closed with why, so she is
        not left waiting. A slip she handed back (<做不了>) was closed already."""
        sid = job['slip']
        try:
            entry = self.meetings.get(sid)
        except ValueError:  # a damaged meeting book is left as it is (meet.Book._load)
            return
        if not entry or entry['state'] != 'working':
            return
        if job['ok']:
            try:
                self._slip_mark(sid, passed=True)  # kept, so reopening Leswi still delivers it (resume_slips)
            except (KeyError, ValueError, OSError):
                pass
            self._deliver_slip(sid)
            return
        why = '用户停止了' if job['stopped'].is_set() else (job.get('reason') or '这一轮没有顺利做完')
        try:
            self.meetings.move(sid, 'failed', reason=f'工作群没有做完：{why}'[:300])
        except (ValueError, KeyError):
            return
        self.on_event('notice', {'text': f"陪伴区的{self.label(entry['member'])}递来的单子没有做完（{why}），东西没送回去。"})

    def _take_cannot(self, member, raw):
        """A work member handed the slip of her round back as out of its scope: the slip is closed as failed with her
        reason. -> (raw without the blocks, problems)."""
        found = CANNOT.findall(raw or '')
        if not found:
            return raw, []
        raw = CANNOT.sub('', raw).strip()
        sid = (self.busy.get(member) or {}).get('slip')
        if sid is None:
            return raw, ['"做不了"只用来交回生活区递来的单子，这一轮不是，没有交回。']
        value = found[-1].strip()
        try:
            parsed = json.loads(value)
            value = parsed.get('原因') if isinstance(parsed, dict) else parsed
        except ValueError:
            pass
        reason = ' '.join(str(value or '').split())[:300]
        if not reason:
            return raw, ['"做不了"要写原因。']
        try:
            moved = self.meetings.move(sid, 'failed', reason=reason)
        except (ValueError, KeyError) as exc:
            return raw, [f'单子没有交回：{exc}']
        if moved:
            self.on_event('notice', {'text': f"{self.label(member)} 把陪伴区递来的单子交回了，做不了：{reason}"})
        return raw, []

    def _slip_round(self, member):
        """The slip entry when this member's round is the doer's round of a slip still being worked on, else None."""
        sid = (self.busy.get(member) or {}).get('slip')
        if sid is None:
            return None
        try:
            entry = self.meetings.get(sid)
        except ValueError:
            return None
        return entry if entry and entry['state'] == 'working' else None

    def _goods_folder(self):
        # Staged PNGs travel with the existing sticker export until the slip is delivered.
        return self.root / 'stickers' / '.meet-goods'

    def _read_goods(self, raw, folder):
        """The goods in one reply -> ({delivery, skills, stickers: [(name, png bytes)]}, problems). All or nothing."""
        problems, skills, stickers = [], [], []
        delivery = meet.read_delivery(raw)
        if delivery is None:
            problems.append('交货单要正好一张，只写"交了什么""怎么用"两栏')
        builtin = {s['name'] for s in self.life_skills.all() if s['builtin']}
        for text in skill_blocks.NEW.findall(raw):
            try:
                value = json.loads(text.strip())
            except ValueError:
                value = None
            if not isinstance(value, dict):
                problems.append('技能段不是有效的 JSON')
                continue
            name, body = str(value.get('名称', '')).strip()[:40], str(value.get('内容', '')).strip()[:skill_blocks.MAX_TEXT]
            if not name or not body:
                problems.append('技能要有名称和内容')
            elif name in builtin:
                problems.append(f'"{name}"是 Leswi 自带的技能，换个名字')
            elif self.life_skills.page_for(name, value.get('说明', ''), body)[0].exists():  # same name, not same folder name
                problems.append(f'生活库里已经有"{name}"，请给新技能换个名字，保留原来的做法')
            else:
                skills.append({'名称': name, '说明': str(value.get('说明', '')).strip()[:200], '内容': body})
        found = GOODS_STICKER.findall(raw)
        if len(found) > GOODS_STICKERS:
            problems.append(f'一张单子最多交 {GOODS_STICKERS} 张表情')
        base = pathlib.Path(folder).resolve() if folder else None
        for text in found[:GOODS_STICKERS]:
            try:
                value = json.loads(text.strip())
            except ValueError:
                value = None
            name = str(value.get('名称', '')).strip() if isinstance(value, dict) else ''
            path = str(value.get('文件', '')).strip() if isinstance(value, dict) else ''
            if not name or not path:
                problems.append('表情要写"名称"和"文件"')
                continue
            target = (base / path).resolve() if base else None
            if target is None or not target.is_relative_to(base) or target.suffix.lower() != '.png' or not target.is_file():
                problems.append(f'表情文件"{path}"不在项目里，或不是 PNG')
                continue
            data = target.read_bytes()
            if len(data) > GOODS_PNG_BYTES or not data.startswith(b'\x89PNG\r\n\x1a\n'):
                problems.append(f'表情文件"{path}"不是 PNG，或超过 2 MB')
                continue
            stickers.append((name[:12], data))
        return {'delivery': delivery, 'skills': skills, 'stickers': stickers}, problems

    def _take_goods(self, member, raw):
        """In a slip's own round: the delivery slip, new skills and stickers are taken out of the reply and kept with the
        slip in the meeting book (the newest complete set wins; stickers are copied aside, so the project may change
        later). Nothing is installed here, and a <新技能> in such a round never reaches the work library."""
        entry = self._slip_round(member)
        if entry is None or not (meet.BACK_CARD.search(raw) or skill_blocks.NEW.search(raw) or GOODS_STICKER.search(raw)):
            return raw
        goods, problems = self._read_goods(raw, entry.get('project') or self.project())
        raw = GOODS_STICKER.sub('', skill_blocks.NEW.sub('', meet.BACK_CARD.sub('', raw))).strip()
        if not problems:
            staging = self._goods_folder() / f"{entry['id']}-{uuid.uuid4().hex[:8]}"
            book, old = self.meetings, None
            try:
                staging.mkdir(parents=True)
                names = []
                for i, (name, data) in enumerate(goods['stickers']):
                    (staging / f'{i}.png').write_bytes(data)
                    names.append({'名称': name, 'file': f'{i}.png'})
                with book.lock:
                    data = book._load()
                    kept = next((s for s in data['slips'] if s['id'] == entry['id']), None)
                    if kept is None or kept['state'] != 'working':
                        raise ValueError('这张单子已经处理过了')
                    old = (kept.get('goods') or {}).get('folder')
                    kept['goods'] = {'delivery': goods['delivery'], 'skills': goods['skills'], 'stickers': names,
                                     'folder': staging.name, 'by': member, 'at': time.time()}
                    book._save(data)
            except (OSError, ValueError) as exc:
                shutil.rmtree(staging, ignore_errors=True)
                problems.append(str(exc))
            else:
                if old:
                    shutil.rmtree(self._goods_folder() / old, ignore_errors=True)
        if problems:
            text = '递单的东西没有收下：' + '；'.join(problems) + '。交货单和东西要在同一个回答里一起写对。'
            self.on_event('notice', {'text': f'{self.label(member)} {text}'})
            self.keep_notice(text, 'notice', member)
        return raw

    def _deliver_slip(self, sid):
        """A slip's round finished well: its goods go into the life area (skills into the life library only, stickers
        into her sticker book), the slip is marked delivered, then she is asked to tell the user herself. Safe to call
        again, e.g. after reopening Leswi: what is in place is written the same way again, and "到了" is said once,
        only after it is."""
        try:
            entry = self.meetings.get(sid)
        except ValueError:  # a damaged meeting book is left as it is (meet.Book._load)
            return
        if not entry or entry['state'] != 'working' or not entry.get('passed'):
            return
        if entry.get('work_space', self.space_id) != self.space_id:
            return
        goods = entry.get('goods')
        if not goods:
            self.meetings.move(sid, 'failed', reason='做完了，但没有交货单，东西没送回去')
            self.on_event('notice', {'text': f"陪伴区的{self.label(entry['member'])}递来的单子做完了，但没有交货单，东西没送回去。"})
            return
        try:
            for skill in goods.get('skills', []):
                # Retry may see our own previous write; never replace a different skill created meanwhile.
                path, expected = self.life_skills.page_for(skill['名称'], skill['说明'], skill['内容'])
                if path.exists() and path.read_text(encoding='utf-8') != expected:
                    raise ValueError(f"生活库里的技能「{skill['名称']}」已存在，保留原来的做法，未覆盖")
                made = self.life_skills.add_from_member(goods.get('by', ''), skill['名称'], skill['说明'], skill['内容'])
                self.life_skills.set_state(made, True)  # the user's one 确定 on her card covered it
            stickers = self.sticker_book(entry['member'])
            for sticker in goods.get('stickers', []):
                stickers.add(sticker['名称'], (self._goods_folder() / goods['folder'] / sticker['file']).read_bytes())
            moved = self.meetings.move(sid, 'delivered', delivery=goods['delivery'])
        except (OSError, ValueError, KeyError) as exc:
            self.on_event('notice', {'text': f"陪伴区的{self.label(entry['member'])}要的东西还没装好（{exc}），"
                                             '下次打开 Leswi 会再试，装好之前不会告诉她到了。'})
            return
        shutil.rmtree(self._goods_folder() / goods['folder'], ignore_errors=True)
        if moved:
            self.on_event('notice', {'text': f"陪伴区的{self.label(entry['member'])}要的东西送回去了：{goods['delivery']['交了什么']}。"
                                             '她会自己告诉你。'})
            self._space_thread(self._thank_for_slip, sid, after=self._tell_slip)

    def _legacy_slip_passed(self, task):
        """A slip sent before 2026-11-06 went through a roadmap task (its tables are kept): did that task pass?"""
        try:
            with self.net.lock:
                row = self.net.db.execute("SELECT count(*) n, sum(state='done') done FROM roadmap_items WHERE task=? AND kind='step'",
                                          (int(task),)).fetchone()
                failed = self.net._meta(f'roadmap_task_failed_{int(task)}')
        except Exception:  # no such table in this container
            return False
        return bool(row['n']) and row['done'] == row['n'] and not failed

    def resume_slips(self, at_start=False):
        """After reopening Leswi: a slip whose round finished but whose goods were not in place yet is delivered.
        at_start: nothing runs yet, so a slip still marked as being worked on was cut off by closing Leswi; it is closed
        with that reason rather than left waiting forever."""
        with self._holding_space():
            if not self.spaces or self.in_life():
                return
            try:
                working = [e for e in self.meetings.open() if e['state'] == 'working']
            except ValueError:
                return
            for entry in working:
                if not entry.get('passed') and entry.get('task') and not entry.get('doer') and self._legacy_slip_passed(entry['task']):
                    self._slip_mark(entry['id'], passed=True)
                    entry['passed'] = True
                if entry.get('passed'):
                    self._deliver_slip(entry['id'])
                elif at_start:
                    try:
                        self.meetings.move(entry['id'], 'failed', reason='上次关闭 Leswi 时还没做完，东西没送回去')
                    except (ValueError, KeyError):
                        pass

    def _delivered_line(self, entry, *, english=False):
        slip, back = entry['slip'], entry['delivery']
        if english:
            went = ('You asked in person' if (entry.get('visit') or {}).get('lines') else 'You sent the work group a request')
            return (f"{went}: “{slip['需求']}”. It is ready: {back['交了什么']}. How to use it: {back['怎么用']}. "
                    'Tell the user yourself. They have not heard yet.')
        went = '你去工作群当面要的' if (entry.get('visit') or {}).get('lines') else '你递给工作群的单子'
        return (f"{went}「{slip['需求']}」做好了，已经放好：{back['交了什么']}。怎么用：{back['怎么用']}。"
                '用户还不知道，你自己告诉用户一声。')

    def _thank_for_slip(self, sid):
        """Finish the visit in the work space before she tells the user at home."""
        try:
            entry = self.meetings.get(sid)
        except ValueError:
            return
        if not entry or entry['state'] != 'delivered' or entry['member'] not in self.companions:
            return
        self._visit_thanks(entry)
        return entry

    def _tell_slip(self, entry):
        """She reaches out by herself to say it came; only what she really said marks the slip as told."""
        if entry is None:
            return
        single = self.spaces.single_of(entry['member']) if self.spaces else None
        if not single:
            return
        try:
            said = self.companion_say(entry['member'], self._delivered_line(entry, english=self.prompt_english()), 'slip', space_id=single['id'])
        except Exception as exc:  # she is asked again in her next answer (life_prompt)
            try:
                with self._her_net(entry['member']) as (net, _life):
                    Accounting(net, entry['member'], 'slip').error('slip', 1, False, exc)
            except LifeGone:
                pass
            return
        if said:
            self.meetings.move(entry['id'], 'told')

    def _slips_to_tell(self, member):
        try:
            return [e for e in self.meetings.of(member) if e['state'] == 'delivered']
        except ValueError:
            return []

    def _slips_told(self, member):
        """She answered the user with "it came" in her prompt: those slips are told (not ones that came meanwhile)."""
        for sid in self.slips_telling.pop(member, ()):
            try:
                self.meetings.move(sid, 'told')
            except (ValueError, KeyError):
                pass

    def _visit_of(self, sid):
        visit = dict((self.meetings.get(sid) or {}).get('visit') or {})
        visit.setdefault('lines', [])
        visit.setdefault('asked', 0)
        return visit

    def _visit_change(self, sid, change):
        book = self.meetings
        with book.lock:
            data = book._load()
            entry = next((s for s in data['slips'] if s['id'] == sid), None)
            if entry is None:
                raise KeyError('没有这张单子。')
            visit = entry.setdefault('visit', {})
            visit.setdefault('lines', [])
            visit.setdefault('asked', 0)
            change(visit)
            book._save(data)
            return copy.deepcopy(visit)

    def _visit_keep(self, sid, i, line, side, net, session):
        """Record one visit line in net once. Before recording, the meeting book notes the last original id there; if
        the run was cut off after the line went into net but before its id came back to the book, the run again
        finds that line (same speaker, session and words, after the noted id) instead of recording it twice.
        Returns (id, newly recorded)."""
        mark = side + '_after'
        if mark in line:
            found = net.db.execute('SELECT id FROM originals WHERE id>? AND member=? AND session=? AND hash=? '
                                   'ORDER BY id LIMIT 1',
                                   (line[mark], line['who'], session, hashlib.sha256(line['text'].encode('utf-8')).hexdigest())).fetchone()
            if found:
                rid = found[0]
                self._visit_change(sid, lambda v: v['lines'][i].update({side: rid}))
                return rid, False
        else:
            after = net.db.execute('SELECT max(id) FROM originals').fetchone()[0] or 0
            self._visit_change(sid, lambda v: v['lines'][i].update({mark: after}))
        rid = net.record('ai', line['text'], member=line['who'], session=session,
                         model=line.get('model', ''), effort=line.get('effort', ''),
                         prompt_details=line.get('prompt_details'))
        self._visit_change(sid, lambda v: v['lines'][i].update({side: rid}))
        return rid, True

    def _visit_record(self, sid):
        """Every line of the visit not recorded yet goes into the work net (串门) and into her life net (在工作群),
        word for word; a line already recorded is never recorded again, even when cut off halfway (_visit_keep)."""
        lines = self._visit_of(sid)['lines']
        for i, line in enumerate(lines):
            if line.get('work'):
                continue
            rid, _new = self._visit_keep(sid, i, line, 'work', self.net, VISIT)
            line['work'] = rid
            self.on_event('reply', {'member': line['who'], 'id': rid, 'text': line['text'], 'session': VISIT, 'notes': 0,
                                    'problems': [], 'joint': None, 'drew': False, 'asked_to_draw': False, 'gallery': []})
        if all(line.get('life') for line in lines):
            return
        with self._her_net(self.meetings.get(sid)['member']) as (net, life):
            for i, line in enumerate(lines):
                if line.get('life'):
                    continue
                if 'model' not in line:  # Older pending lines only have metadata in the work original.
                    with self.net.lock:
                        row = self.net.db.execute('SELECT model, effort FROM originals WHERE id=?', (line['work'],)).fetchone()
                    if row:
                        line.update(model=row['model'] or '', effort=row['effort'] or '')
                rid, _new = self._visit_keep(sid, i, line, 'life', net, AT_WORK)
                if life and life.viewed():
                    life.on_event('reply', {'member': line['who'], 'id': rid, 'text': line['text'], 'session': AT_WORK,
                                            'notes': 0, 'problems': [], 'joint': None, 'drew': False,
                                            'asked_to_draw': False, 'gallery': []})

    def _visit_line(self, sid, who, text, items=(), *, metadata, **marks):
        """Keep the line and its request metadata together, then record them on both sides."""
        line = {'who': who, 'text': text, **metadata}
        index = len(self._visit_change(sid, lambda v: (v['lines'].append(line), v.update(marks)))['lines']) - 1
        self._visit_record(sid)
        mine = [item for item in items if item.get('kind') == 'self']
        if mine:
            rid = self._visit_of(sid)['lines'][index]['life']
            with self._her_net(self.meetings.get(sid)['member']) as (net, _life):
                for item in mine:
                    chapters.add_note(net, who, item.get('title', ''), item.get('body', ''), rid)

    def _visit_talk(self, sid, reader=None):
        return '\n'.join(f"{'我' if line['who'] == reader else self.label(line['who'])}：{line['text']}"
                         for line in self._visit_of(sid)['lines'])

    def _visit_metadata(self, member, account):
        return {'model': str(account.reply_model or self.model_of(member))[:80],
                'effort': self.effort_of(member) if account.reply_effort is None else account.reply_effort}

    def _guest_say(self, entry, step, doer='', picture=None, what=''):
        """Her line, notes and request metadata from the life prompt for this visit."""
        guest, slip = entry['member'], entry['slip']
        talk = self._visit_talk(entry['id'], guest)
        where = ('[你在串门] 用户点了确定，你带着自己递的单子来到工作群，当面找人帮忙，说几句就回去。'
                 '你还是你，记得的事都在，说什么、说多少由你自己判断；这里说的话工作群的人都听得到，你回去以后也记得。')
        if step != '道谢':
            where += '附的图是你现在的头像，画你的时候对方会照着画。' if picture else '这次没带上你的头像。'
        where += '\n[你的单子] ' + '；'.join(f'{name}：{slip[k]}' for k, name in
                                           (('需求', '要什么'), ('完成标准', '怎样算完成'), (companion.WHY, '为什么想要'))
                                           if slip.get(k))
        if talk:
            where += '\n[这次在工作群说过的话]\n' + talk
        where += '\n[现在] ' + VISIT_STEPS[step].format(doer=self.label(doer), what=what)
        with self._her_net(guest) as (net, _life):
            snapshot = chapters.identity_snapshot(net, guest)
            memories = self.memory_for(guest, slip['需求'] + '\n' + talk[-300:], net=net, identity_page=snapshot).text
            prompt = self.life_prompt(guest, [guest], '', memories, self._recent_lines(net), net=net, ping=where)
            account = Accounting(net, guest, 'chat')
            with self._her_request(guest, web=False):  # a visit offers no search; nothing a work round left on her shell
                reply = account.send(self.companions[guest], prompt, self._cancel(guest),
                                     **({'images': [picture]} if picture and step != '道谢' else {}))
            metadata = self._visit_metadata(guest, account)
            if (details := account.prompt_details) is not None:
                metadata['prompt_details'] = details
            raw = chapters.take_identity(net, guest, reply, expected=snapshot)
            shown, items, _ = split_notes(raw)
            shown, _used = split_used(shown)
            shown = companion.take_mood(net, guest, shown)
        shown, _ = companion.take_stickers(companion.SILENCE.sub('', shown), book=None)  # her stickers stay at home
        if not self.developer_mode():
            shown = hide_internals(shown)
        return shown.strip()[:600], items, metadata

    def _doer_say(self, doer, entry, visit, picture):
        """The doer's question or answer, and the metadata of that request."""
        slip = entry['slip']
        prompt = (f'我是 {self.label(doer)}，在用户的 AI 群聊里。\n[串门] 生活区的{self.label(entry["member"])}带着单子来工作群找我，'
                  '人就在这儿，可以当面问她。\n[单子] ' + '；'.join(f'{name}：{slip[k]}' for k, name in
                                                         (('需求', '要什么'), ('完成标准', '怎样算完成'), (companion.WHY, '为什么想要'))
                                                         if slip.get(k))
                  + ('\n附图是她现在的头像，要画她就照着画。' if picture else '\n这次没带上她的头像。')
                  + '\n[这次说过的话]\n' + self._visit_talk(entry['id'], doer)
                  + f'\n[现在] 我还可以问她 {VISIT_QUESTIONS - visit["asked"]} 次。单子上不清楚、又会影响做出来的样子的，就问一句，'
                  '只写在 <问她>…</问她> 里；已经够清楚就不问，用一句话回她（比如"好，我去做"）。这一轮只说话，不动文件。')
        account = Accounting(self.net, doer, 'chat')
        reply = account.send(self.members[doer], prompt, self._cancel(doer),
                             **({'images': [picture]} if picture else {}))
        metadata = self._visit_metadata(doer, account)
        asked = ASK_HER.search(reply or '')
        if asked and asked.group(1).strip():
            return 'ask', asked.group(1).strip()[:300], metadata
        shown, _items, _ = split_notes(reply or '')
        shown, _used = split_used(shown)
        if not self.developer_mode():
            shown = hide_internals(shown)
        return 'reply', shown.strip()[:300], metadata

    def _visit(self, doer, entry, picture):
        """Before the doer's first round: she greets them and says what she wants; the doer may ask her twice; about
        six lines in all. -> what the doer's round is told about it."""
        sid, guest = entry['id'], entry['member']
        name = self.label(guest)
        if not self._visit_of(sid)['lines']:
            self.on_event('notice', {'text': f'陪伴区的{name}来工作群串门了，' + ('带着她现在的头像。' if picture else
                                                                         '这次没带上她的头像（拿不到）。')})
        try:
            self._visit_record(sid)  # what was said before an interruption and not kept yet: kept now, once
            visit = self._visit_of(sid)
            while not visit.get('done') and not self._cancel(doer).is_set():
                lines = visit['lines']
                if lines and lines[-1]['who'] == guest:  # the doer's turn
                    if visit['asked'] >= VISIT_QUESTIONS or len(lines) >= VISIT_LINES - 1:
                        visit = self._visit_change(sid, lambda v: v.update(done=True, full=True))
                        break
                    kind, said, metadata = self._doer_say(doer, entry, visit, picture)
                    if said:
                        self._visit_line(sid, doer, said, metadata=metadata, asked=visit['asked'] + (kind == 'ask'))
                    if kind != 'ask' or not said:
                        visit = self._visit_change(sid, lambda v: v.update(done=True))
                        break
                else:  # she greets them, or answers the doer's question
                    said, items, metadata = self._guest_say(entry, '回答' if lines else '打招呼', doer, picture)
                    if not said:
                        visit = self._visit_change(sid, lambda v: v.update(done=True))
                        break
                    self._visit_line(sid, guest, said, items, metadata=metadata)
                visit = self._visit_of(sid)
        except Exception as exc:  # the slip is enough to work from: the round goes on with what was said
            self.log_error(guest, 'visit', 1, False, exc)
            self.on_event('notice', {'text': f'{name} 的串门没说完（{exc}），照单子和已经说过的话做。'})
            visit = self._visit_of(sid)
        talk = self._visit_talk(sid, doer)
        if not talk:
            return f'[串门] 生活区的{name}这次没能当面说上话：照单子做，拿不准的写进交货单，不替她编。'
        return (f'[串门] 生活区的{name}本人来过工作群，下面是你们当面说的话（原样，也在聊天记录里）：\n{talk}\n'
                + ('问满了，不再叫她：照单子和她说过的话做，' if visit.get('full') else '')
                + '拿不准的写进交货单，不替她编。')

    def _slip_picture(self, entry):
        return companion.current_avatar(self.companions[entry['member']].persona, self.root / 'avatars')

    def _visit_for_build(self, member, sid, text, mine):
        """The doer's round on a slip: she comes over before it, and her current picture goes with it as the reference
        (user 2026-11-02); without one, the round is told so."""
        try:
            entry = self.meetings.get(sid)
        except ValueError:
            entry = None
        if not entry or entry['member'] not in self.companions:
            return text
        picture, name = self._slip_picture(entry), self.label(entry['member'])
        if entry['state'] == 'working':
            text += '\n\n' + self._visit(member, entry, picture)
        if picture:
            mine['images'] = [picture] + list(mine.get('images') or [])
            return text + f'\n附图是生活区的{name}现在的头像：要画她就照着画。'
        return text + f'\n这次没带上生活区的{name}的头像（拿不到）：要画她的话，在交货单里写明没有参考图。'

    def _visit_thanks(self, entry):
        """After the goods came back: she thanks them in the work group, once, if she came over herself."""
        visit = entry.get('visit') or {}
        if not visit.get('lines') or visit.get('thanked') or len(visit['lines']) >= VISIT_LINES:
            return
        try:
            said, items, metadata = self._guest_say(entry, '道谢', what=entry['delivery']['交了什么'])
            if said:
                self._visit_line(entry['id'], entry['member'], said, items, metadata=metadata, thanked=True)
            else:
                self._visit_change(entry['id'], lambda v: v.update(thanked=True))
        except Exception as exc:  # she still tells the user at home
            self.log_error(entry['member'], 'visit', 1, False, exc)

