"""Picture retrieval, drawing and skill requests."""
import concurrent.futures
import datetime
import pathlib
import re
import time
import uuid
from . import background_draw, chapters, fetch, lane_background, layers, modes, prompt_locale as en, worklog
from .attachments import Attachment, image_kind, names_line, safe_name
from .attachments import CATALOG_DAYS, CATALOG_MAX, FIND_MAX, FIND_ROUNDS, IMAGES, SENT_SIDE, TAKE_MAX, TAKE_ROUNDS, is_shrunk, match_score, picture_key, picture_keys, picture_parts, picture_size
from .connectors import CLIConnector

GPT_WEB_ENABLED = False  # see draw_engine


class PicturesMixin:
    # User request 2026-10-29: Codex drew a logo, the user asked Claude "是长这样的嘛", and Claude had only the words.
    # Recent pictures are candidates for a visual follow-up. Older pictures stay available by number.
    LOOK_BACK, SHARED_MAX = 6, 4

    def recent_pictures(self, lane=''):
        """[(name, raw, kind, note)]: the pictures of the user's previous message, then those of the newest member reply
        with some among the last few messages. lane: the side thread the new message is in; another's are not "previous"."""
        with self.net.lock:
            rows = self.net.db.execute('SELECT id, speaker, member FROM originals WHERE lane=? ORDER BY id DESC LIMIT ?',
                                       (lane or '', self.LOOK_BACK)).fetchall()
        out, user_seen, reply_seen = [], False, False
        for row in rows:
            if row['speaker'] == 'user':
                if not user_seen:  # only the previous message; older ones are asked for by number
                    user_seen = True
                    for key, name, raw in self._kept_pictures(row['id']):
                        out.append((name, raw, image_kind(raw), f'[附图：{name}（{picture_key(key)}），是用户上一条消息里的图，'
                                                                 '随本条消息一起提供，供你参考]'))
                continue
            if reply_seen:
                continue
            found = [(key, name, raw) for key, name, raw in self._kept_pictures(row['id'])][:self.SHARED_MAX]
            # Found 2026-10-29: pictures a member drew are kept in the gallery, not with the reply's files.
            for item in ([] if found else self.gallery.for_reply(row['id']))[:self.SHARED_MAX]:
                try:
                    raw, _ = self.gallery.picture(item['id'])
                    image_kind(raw)
                    found.append((('gallery', item['id']), item['name'], raw))
                except Exception:
                    continue
            if found:
                reply_seen = True
                out += [(name, raw, image_kind(raw), f'[附图：{name}，是 {self.label(row["member"])} 刚才那条回复里的图（{picture_key(key)}），'
                                                     '随本条消息一起提供，供你参考]') for key, name, raw in found]
        return out

    def choose_picture_references(self, text, candidates, has_new_image):
        """Select relevant old pictures with the local model. The numbered originals remain available on demand."""
        options = '\n'.join(f'{i}. {p[3]}' for i, p in enumerate(candidates, 1))
        guide = (
            '用户这条消息已经附了新图。任务只决定是否还要加送旧图。'
            '如果候选 1 是用户上一张截图，“这张和我上一张截图比较一下”输出 {"参考图":[1]}。'
            '“看看这张的右上角”“这个按钮是啥”都在问新图，输出 {"参考图":[]}。'
            '用户明确问上一张、旧截图或要比较新旧图时，才选对应的旧图。'
            if has_new_image else
            '用户没有附新图。在追问画面中的位置、按钮、外观，或用“这样”“那个”接着问图，即使省略“图”字也按旧图语境理解。'
            '候选 1 是上一条截图且只有它一张时，“左上角那个按钮呢”输出 {"参考图":[1]}。'
            '只确认收到、纯文字问题和另一个话题都输出 {"参考图":[]}。')
        question = ('从候选旧图挑出本轮需要实际看到的图，只输出 JSON，参考图字段是相关编号的数组。'
                    + guide + '\n候选旧图：\n' + options + '\n用户的话：' + text[:800])
        try:
            value = self.caretaker.models.chat_json(question, max_tokens=40)
        except Exception:
            return []
        numbers = value.get('参考图') if isinstance(value, dict) else None
        if not isinstance(numbers, list):
            return []
        selected = {n for n in numbers if type(n) is int}
        return [p for i, p in enumerate(candidates, 1) if i in selected]

    def _kept_pictures(self, original_id):
        """[(key, name, raw)] of the PNG / JPG files kept with one message (what members can be given)."""
        out = []
        for f in self.files_for(original_id):
            if pathlib.PurePath(f['name']).suffix.lower() not in IMAGES:
                continue
            try:
                name, raw = self.read_file(original_id, f['index'])
                image_kind(raw)
                out.append((('kept', int(original_id), f['index']), name, raw))
            except Exception:
                continue
        return out

    def _picture_line(self, key):
        """(when, line) of one stored picture in the list members see; KeyError when the number names nothing."""
        def when_of(created):
            stamp = datetime.datetime.fromisoformat(created)
            return stamp if stamp.tzinfo else stamp.replace(tzinfo=datetime.timezone.utc)

        def row_of(original_id):
            with self.net.lock:
                return self.net.db.execute('SELECT speaker, member, created FROM originals WHERE id=?', (int(original_id),)).fetchone()
        if key[0] == 'kept':
            folder = self.net.folder / 'attachments'
            found = next(folder.glob(f'{key[1]}_{key[2]}_*.mna'), None) if folder.is_dir() else None
            row = row_of(key[1])
            if not found or not row or pathlib.PurePath(found.stem).suffix.lower() not in IMAGES:
                raise KeyError(picture_key(key))
            name = found.stem.split('_', 2)[2]
            frame = re.search(r'第_(\d+)_帧_([\d.]+)_秒', name)
            who = ('用户发的视频画面' + (f' 第 {frame.group(1)} 帧 {frame.group(2)} 秒' if frame else '') if frame else '用户贴的') \
                if row['speaker'] == 'user' else f'{self.label(row["member"])} 回复里附的'
            when = when_of(row['created'])
            return when, f'{picture_key(key)} · {when.astimezone():%m-%d %H:%M} · {who} · 原话 #{key[1]} · {name}'
        item = self.gallery.item(key[1])
        task = self.gallery.state['tasks'].get(str(item['task']), {})
        row = row_of(item['reply']) if item.get('reply') else None
        who = self.label(row['member']) if row and row['member'] else '成员'
        when = datetime.datetime.fromtimestamp(item['created'], datetime.timezone.utc)
        kept = '' if item['full'] else '（原图已清理，只剩小图）'
        return when, (f'{picture_key(key)} · {when.astimezone():%m-%d %H:%M} · {who} 画的「{task.get("subject", "")[:40]}」'
                      f'第 {item["version"]} 版{kept}')

    def picture_catalog(self, now=None):
        """[(key, line)] of the pictures kept in the last CATALOG_DAYS days, newest first, at most CATALOG_MAX."""
        now = now or datetime.datetime.now(datetime.timezone.utc)
        folder = self.net.folder / 'attachments'
        kept = []
        for path in (folder.glob('*.mna') if folder.is_dir() else []):
            parts = path.stem.split('_', 2)
            if len(parts) == 3 and parts[0].isdigit() and parts[1].isdigit() and pathlib.PurePath(parts[2]).suffix.lower() in IMAGES:
                kept.append(('kept', int(parts[0]), int(parts[1])))
        keys = sorted(kept, key=lambda k: (-k[1], -k[2]))[:CATALOG_MAX]
        keys += [('gallery', i['id']) for i in self.gallery.all()[:CATALOG_MAX]]
        out = []
        for key in keys:
            try:
                when, line = self._picture_line(key)
            except (KeyError, ValueError):
                continue
            if now - when <= datetime.timedelta(days=CATALOG_DAYS):
                out.append((when, key, line))
        out.sort(key=lambda x: x[0], reverse=True)
        return [(key, line) for _, key, line in out[:CATALOG_MAX]]

    def fetch_round_pictures(self, member, wants, taken, count, room):
        requested, problems, full = wants
        finds = [key[1] for key in requested if key[0] == 'find']
        keys = [key for key in requested if key[0] != 'find']
        taking = bool(problems or not requested or any(key not in taken for key in keys))
        if (taking and count['take'] >= TAKE_ROUNDS) or (finds and count['find'] >= FIND_ROUNDS):
            raise RuntimeError(f'{self.label(member)} 取图次数用完仍没有给出回答，本轮未记录它的发言。')
        count['take'] += taking
        count['find'] += bool(finds)
        self.on_event('fetch', {'member': member, 'problems': problems, **fetch.said_as(picture_parts(requested))})
        parts = [self.find_pictures(words) for words in finds[:FIND_ROUNDS]]
        if len(finds) > FIND_ROUNDS:
            parts.append(f'一次最多按 {FIND_ROUNDS} 个描述找，没有找：' + '、'.join(finds[FIND_ROUNDS:]))
        if taking or keys:
            text, _ = self.take_pictures(keys, problems, room=room, full=full, taken=taken)
            parts.append(text)
        return '\n\n'.join(parts)

    def take_pictures(self, keys, problems=(), room=TAKE_MAX, full=False, *, taken=None):
        """(text for the member, [(name, raw, kind)]): exactly the numbered pictures, each with its list line; a number
        that names nothing, or a picture that cannot be read, is said so and nothing else is given in its place.
        room: pictures still allowed this answer. Unless full, a large picture is sent shrunk to SENT_SIDE."""
        out, given = ['[软件按编号取回的图]'] + ['请求有问题：' + p for p in problems], []
        room = min(TAKE_MAX, room)
        for key in keys:
            label = picture_key(key)
            previous = taken.get(key) if taken is not None else None
            if previous and (not full or not previous[1]):
                out.append(f'{label}：本轮已经附上，请看随消息提供的同编号图片。')
                continue
            if not previous and room <= 0:
                out.append(f'{label}：超出这一轮能取的张数（每轮最多 {TAKE_MAX} 张），没有取。')
                continue
            try:
                if key[0] == 'work':
                    raw = worklog.picture(self.net, key[1], key[2])
                    line, name, small = label, '工作截图.png', ''
                else:
                    _, line = self._picture_line(key)
                if key[0] == 'kept':
                    name, raw = self.read_file(key[1], key[2])
                    small = '这是放久后缩小过的版本（长边 512），细节可能看不清' if is_shrunk(raw) else ''
                elif key[0] == 'gallery':
                    item = self.gallery.item(key[1])
                    raw, _ = self.gallery.picture(key[1])
                    name = item['name']
                    small = '' if item['full'] and self.gallery._full(key[1]).exists() else '原图已清理，这是小图（长边 192），细节可能看不清'
                kind = image_kind(raw)
            except KeyError:
                out.append(f'{label}：找不到这个编号，没有取，也没有拿别的图代替。')
                continue
            except (OSError, ValueError, RuntimeError):
                out.append(f'{label}：这张图读不出来，没有取，也没有拿别的图代替。')
                continue
            how, shrunk = '（原图）', False
            if not small:
                size = picture_size(raw)
                if size and max(size) <= SENT_SIDE:
                    pass  # already small: the original is the shrunk version
                elif full:
                    how = '（原图，按你的要求）'
                else:
                    try:
                        raw = self.shrinker(raw)
                        kind = image_kind(raw)
                        how = f'（缩小版，长边 {SENT_SIDE}；要看细节可以加 "原图":true 再取）'
                        shrunk = True
                    except Exception:
                        how = '（缩小没做成，发的是原图）'
            picture = (f'{label} {name}', raw, kind)
            if taken is not None:
                taken[key] = (picture, shrunk)
            if previous is None:
                room -= 1
            given.append(picture)
            out.append(f'{line}：已随本条消息附上' + (f'。注意：{small}。' if small else how + '。'))
        out.append('请对一下这些图是不是你要的那几张；不对就说明，或换个编号再取。')
        return '\n'.join(out), given

    def find_pictures(self, words):
        """Text only: the drawings some words describe, by the requests, descriptions and 定稿 summary the gallery
        keeps (by words and by meaning). Finished and newest first; the older versions of one drawing folded into one
        line. No picture is sent here; the member takes one by number afterwards."""
        tasks = {int(t['id']): t for t in self.gallery.state['tasks'].values()}
        items = self.gallery.all()  # newest first
        versions = {}
        for item in items:
            versions.setdefault(int(item['task']), []).append(item)
        scores = {}
        texts = {}
        for tid, task in tasks.items():
            if tid not in versions:
                continue
            texts[tid] = ' '.join([task.get('subject', '')] + [r[1] for r in task.get('requests', [])]
                                  + [i.get('description', '') for i in versions[tid]] + [task.get('summary', '')])
            score = match_score(words, texts[tid])
            if score:
                scores[tid] = max(scores.get(tid, 0), score)
        for tid, similar in self._drawing_meanings(words, texts).items():  # "图标" finds "logo", which words cannot
            scores[tid] = max(scores.get(tid, 0), 1 + similar)
        if not scores:
            return f'[按描述找图] 找“{words}”：没有找到。画廊里只有成员画过的图；换个说法再找，或者直说看不到，请用户说说是哪张。'
        found = sorted(scores, key=lambda tid: (not tasks[tid].get('final'), -scores[tid], -versions[tid][0]['id']))
        out = [f'[按描述找图] 找“{words}”（只有文字，没有发图；想看哪张，再用 <取图>{{"图":["画廊编号"]}}</取图> 取）：']
        for tid in found[:FIND_MAX]:
            task, group = tasks[tid], versions[tid]
            lead = next((i for i in group if i['id'] == task.get('final')), group[0])
            row = self._original_row(lead['reply']) if lead.get('reply') else None
            who = self.label(row['member']) if row and row['member'] else '成员'
            when = datetime.datetime.fromtimestamp(lead['created'], datetime.timezone.utc).astimezone()
            asked = '；'.join(r[1] for r in task.get('requests', []))
            asked = asked if len(asked) <= 80 else asked[:80] + '…'
            state = '定稿' if lead['final'] else '最新版，未定稿'
            kept = '' if lead['full'] else '，原图已清理，只剩小图'
            out.append(f'- 画廊{lead["id"]}：第 {lead["version"]} 版（{state}{kept}）· {who} 画的 · {when:%m-%d %H:%M} · 要求：{asked}')
            rest = sorted((i for i in group if i['id'] != lead['id']), key=lambda i: i['version'])
            if rest:
                out.append('  同一张的其他版本：' + '、'.join(f'第 {i["version"]} 版 画廊{i["id"]}' for i in rest))
        if len(found) > FIND_MAX:
            out.append(f'另有 {len(found) - FIND_MAX} 组没列出；说得更具体一点可以缩小范围。')
        return '\n'.join(out)

    MEANING_TASKS = 80  # drawings compared by meaning per search, newest first

    def _drawing_meanings(self, words, texts):
        """{task: similarity} of the drawings whose requests mean what the words say, by the local embedding model
        (the one the memory search uses). Each drawing's text is embedded once and kept while it stays the same.
        {} when the model is not available: the word match still works."""
        place = str(self.gallery.folder)  # rooms and spaces have their own galleries, numbered from 1 each
        cache = {tid: self.drawing_vectors.get((place, tid), (None, None)) for tid in texts}
        recent = sorted(texts, reverse=True)[:self.MEANING_TASKS]
        try:
            missing = [tid for tid in recent if cache[tid][0] != texts[tid]]
            if missing:
                for tid, vec in zip(missing, self.caretaker.models.embed([texts[t][:1500] for t in missing])):
                    cache[tid] = self.drawing_vectors[(place, tid)] = (texts[tid], vec)
            query = self.caretaker.models.embed([words], query=True)[0]
        except Exception:
            return {}
        floor = self.caretaker.warm_score
        out = {}
        for tid in recent:
            similar = float((cache[tid][1] * query).sum())  # both normalized: the cosine
            if similar >= floor:
                out[tid] = similar
        return out

    def _original_row(self, original_id):
        with self.net.lock:
            return self.net.db.execute('SELECT speaker, member FROM originals WHERE id=?', (int(original_id),)).fetchone()

    def _draw(self, text, invited, user_id, recent, recent_size, attached, fresh=False):
        """One member draws; its pictures are kept with its reply and shown in the conversation."""
        member = invited[0]
        draw_layout = {}  # needed even without tracing: the final cut must prefer the side thread's own memories
        memories = self._prepare(text, invited, user_id, quiet=True, draw_layout=draw_layout)
        task = None if fresh or modes.NEW_DRAWING.search(text) else self.gallery.open_task()
        if task:
            self.gallery.add_request(task['id'], user_id, text)
            task_id = task['id']
        else:
            task_id = self.gallery.start_task(text, user_id, text)
        drawn, reference = [], None
        # What a drawing tool on a website gets: only the request (and the earlier ones of this drawing), not our prompt.
        brief = text if not task else ('这是对上一版的修改（参考图就是上一版）。之前的要求：' + '；'.join(r[1] for r in task['requests'] if r[0] != user_id)
                                       + '。这次的修改：' + text)
        with self.busy_lock:
            entry = self.busy[member]
            entry['drawn'], entry['brief'], entry['drawing_task'] = drawn, brief, task_id
            if not entry.get('images'):  # nothing attached: the previous version, or the finished picture it refers to
                reference = self._reference(task, text)
                if reference:
                    entry['images'] = [reference[0]]
        if not task and entry.get('images') and reference:
            self.on_event('notice', {'text': f'按记忆带上了参考图：{reference[1]}'})
        count = modes.draw_count(text)
        self.on_event('thinking', {'member': member, 'drawing': True, 'count': count})
        with concurrent.futures.ThreadPoolExecutor(max_workers=count) as pool:
            outcomes = list(pool.map(lambda i: self._timed(member, self.draw_prompt(member, brief, memories[member], attached,
                                                                                     i, count, recent, draw_layout)),
                                     range(count)))
        outcome = next((o for o in outcomes if 'error' not in o), outcomes[0])
        if count > 1 and 'error' not in outcome:
            failed = sum('error' in o for o in outcomes)
            saved = len((outcome.get('early_gallery') or {}).get('ids', ()))
            outcome = dict(outcome, reply=f'同时画了 {saved + len(drawn)} 张，挑一张喜欢的。' + (f'（有 {failed} 张没画成）' if failed else ''),
                           seconds=max(o['seconds'] for o in outcomes))
        result = self._finish(member, outcome, user_id, drawn=drawn, task=task_id)
        self._record_stats(member, outcome, recent_size, len(memories[member]), kind='draw')
        self._wind_down(member, text, result, user_id)
        self.on_event('done', {'results': {member: result.get('error') is None}})
        return {member: result}

    def _plugin_draw(self, text, drawer, attachments, fresh=False, lane=''):
        """A drawing plugin draws (plugins.py): it gets the request, earlier changes of the same drawing and the
        reference picture, never our prompt or the memory. The pictures go to the gallery like any other."""
        pid = drawer[7:]
        engine = self.plugins.engines('draw').get(pid)
        if engine is None:
            raise RuntimeError(f'画图插件 {pid} 没有勾上。')
        guests = self.joins_work() if not self.in_life() else []
        user_id = self.net.record('user', text + ('\n' + names_line(attachments) if attachments else ''), lane=lane)
        self.quiet.add(user_id)  # like any drawing request: it steers a picture, it is not a memory
        self._keep_attachments(user_id, attachments)
        route = self.route_line('draw', [drawer], {'member': None}, text)
        self.dispatch_event(user_id, '', '分派', '计划', route)
        self.dispatch_event(user_id, drawer, '画图', '等待调用，未确认送达')
        self.on_event('user', {'id': user_id, 'text': text, 'invited': [drawer], 'files': [a.name for a in attachments], 'way': 'draw', 'route': route, 'lane': lane})
        task = None if fresh or modes.NEW_DRAWING.search(text) else self.gallery.open_task()
        if task:
            self.gallery.add_request(task['id'], user_id, text)
            task_id = task['id']
        else:
            task_id = self.gallery.start_task(text, user_id, text)
        brief = text if not task else ('这是对上一版的修改（参考图就是上一版）。之前的要求：' + '；'.join(r[1] for r in task['requests'] if r[0] != user_id)
                                       + '。这次的修改：' + text)
        references = [(a.name, a.raw, a.kind) for a in attachments if a.is_image]
        references += [frame for a in attachments if a.kind == 'video' for frame in a.frames]
        if not references:
            found = self._reference(task, text)
            references = [found[0]] if found else []
        count = modes.draw_count(text)
        self.on_event('thinking', {'member': drawer, 'drawing': True, 'count': count})
        started = time.time()
        self._cancel(drawer).clear()
        try:
            self.dispatch_event(user_id, drawer, '画图', '开始调用，未确认送达')
            pictures = list(engine.draw(brief, references, count, bool(re.search(r'透明|transparent', text, re.I)), self._cancel(drawer)))
        except Exception as exc:
            self.dispatch_event(user_id, drawer, '画图', '调用失败，未确认送达')
            self.log_error(drawer, 'draw', 1, False, exc)
            self.on_event('error', {'member': drawer, 'text': str(exc)[:500], 'attempts': 1})
            self._guest_keep(user_id, guests, {})
            self.on_event('done', {'results': {drawer: False}})
            return {drawer: {'error': str(exc)}}
        self.dispatch_event(user_id, drawer, '画图', '收到图片' if pictures else '没有返回图片')
        shown = f'画好了 {len(pictures)} 张。' if pictures else '这次没有画出图。'
        reply_id = self.net.record('ai', shown + (f'\n（画了 {len(pictures)} 张图，在画廊里）' if pictures else ''), member=drawer,
                                   model=str(getattr(engine, 'model', '') or ''), lane=chapters.lane_of(self.net, user_id))
        gallery = self.gallery.add(task_id, reply_id, [(name, raw) for name, raw, _kind in pictures], shown) if pictures else []
        self.on_event('reply', {'member': drawer, 'id': reply_id, 'text': shown, 'notes': 0, 'problems': [], 'joint': None,
                                'drew': bool(pictures), 'asked_to_draw': True, 'gallery': gallery,
                                'seconds': round(time.time() - started, 1)})
        self._guest_keep(user_id, guests, {drawer: {'id': reply_id}})
        self.on_event('done', {'results': {drawer: bool(pictures)}})
        return {drawer: {'id': reply_id, 'text': shown}}

    DRAW_MEMORY_CHARS = 1200  # a drawing round needs a few related memories, not the whole context

    def draw_prompt(self, member, brief, memory, attached, index=0, count=1, recent=(), draw_layout=None):
        """A drawing round sends only what drawing needs (measured: the full chat prompt added about ten seconds):
        the request and earlier changes of this drawing, a few related memories, and the drawing instructions."""
        plain = chapters.plain_memory(memory)  # one piece here: no layers in a drawing round
        plain, draw_layout = self._fit_background(plain, memory, draw_layout, self.DRAW_MEMORY_CHARS)
        excerpt = '\n'.join(plain.splitlines())[:self.DRAW_MEMORY_CHARS]  # no fetching here
        # DRAW_NOTE names no user (it has no {user} field); the getpass.getuser() once passed to it was never used and
        # raised wherever USERNAME was unset (2026-11-13: a publish's test copy runs with a reduced environment).
        english = self.prompt_english()
        if english:
            parts = [f'[Your role] You are {self.label(member)}, drawing for the user’s AI group chat.',
                     en.DRAW_NOTE,
                     (f'[Variations] This is variation {index + 1} of {count}. The user will choose among them. '
                      'Follow the request and make the composition, pose, or colors distinct.') if count > 1 else '',
                     ('[Relevant memories for reference]\n' + excerpt) if excerpt.strip() else '',
                     ('[Recent chat]\n' + '\n'.join(line[:300] for line in list(recent)[-4:])) if recent else '',
                     '[What the user wants drawn]\n' + brief + ('\n\n' + attached if attached else '')]
        else:
            parts = [f'[你的身份] 你是 {self.label(member)}，在用户的 AI 群聊里负责画图。',
                     modes.DRAW_NOTE,
                     (f'[同时画多张] 这是同时画的第 {index + 1} 张，一共 {count} 张，用户要从里面挑。在符合要求的前提下，'
                      '构图、姿势或配色要和其他几张有明显不同。') if count > 1 else '',
                     ('[可能相关的记忆，只作参考]\n' + excerpt) if excerpt.strip() else '',
                     ('[最近的几句聊天]\n' + '\n'.join(line[:300] for line in list(recent)[-4:])) if recent else '',
                     '[用户要你画的]\n' + brief + ('\n\n' + attached if attached else '')]
        prompt = '\n\n'.join(p for p in parts if p)
        sources = layers.trace_of(memory)
        if not sources or draw_layout is None:
            return layers.Traced(prompt, english=True) if english else prompt
        mine, _ = chapters.split_memory(memory)
        refs = self._draw_memory_refs(plain, len(excerpt), len(mine) + 2 if mine else 0, draw_layout)
        return layers.Traced(prompt, tuple({**source, **refs} for source in sources), english=english)

    @staticmethod
    def _fit_background(plain, memory, layout, limit):
        """Keep the normal cut for the member's own material. Fit only whole borrowed entries in the spare room.
        Use rendered groups, not a search for headings in quoted text. Variations share the input layout."""
        if not layout or len('\n'.join(plain.splitlines())) <= limit:
            return plain, layout
        groups = layout.get('chapter_groups', ())
        borrowed = groups and groups[0][0] in (lane_background.INTRO, lane_background.INTRO_EN)
        words = layout.get('borrowed_words', '')
        if not borrowed and not words:
            return plain, layout
        mine, opening = chapters.split_memory(memory)
        prefix = '\n\n'.join(head + '\n' + '\n'.join(entries.values()) for head, entries in groups)
        prefix = '\n\n'.join(p for p in (prefix, words) if p)
        if not opening.startswith(prefix):
            return plain, layout
        tail = opening[len(prefix):].removeprefix('\n\n')  # notes and retrieved originals
        own = groups[1:] if borrowed else groups
        own_text = '\n\n'.join(head + '\n' + '\n'.join(entries.values()) for head, entries in own)

        def render(main='', said=''):
            return '\n\n'.join(p for p in (mine, main, own_text, said, tail) if p)

        main, kept = '', {}
        if borrowed:
            heading, entries = groups[0]
            for number, text in reversed(entries.items()):
                candidate = {number: text, **kept}
                block = heading + '\n' + '\n'.join(candidate.values())
                if len('\n'.join(render(block).splitlines())) <= limit:
                    main, kept = block, candidate
        if kept:
            own = [(heading, kept), *own]
        ids = layout.get('borrowed_ids', [])
        if words:
            head, *lines = words.split('\n')
            while lines and len('\n'.join(render(main, words).splitlines())) > limit:
                lines.pop(0)
                ids = ids[1:]
                words = head + '\n' + '\n'.join(lines) if lines else ''
        return render(main, words), dict(layout, chapter_groups=own, borrowed_words=words, borrowed_ids=ids)

    @staticmethod
    def _draw_memory_refs(plain, limit, offset, layout):
        def fits(end):
            return len('\n'.join(plain[:end].splitlines())) <= limit

        # Count a reference once its first content character is included. Walk only the rendered entries:
        # a chapter or an original can itself quote a heading that belongs to a different reference.
        delivered_chapters = []
        for heading, entries in layout.get('chapter_groups', ()):
            offset += len(heading) + 1
            for chapter, entry in entries.items():
                header = re.match(r'(?:第 \d+ 章(?:（[^）]*）)?|Chapter \d+(?: \([\d/–]+\))?)\s*', entry)
                if header and header.end() < len(entry) and fits(offset + header.end() + 1):
                    delivered_chapters.append(chapter)
                offset += len(entry) + 1
            offset += 1
        old_offset = len(plain) - layout.get('old_size', 0)
        delivered_originals = [original for original, end in layout.get('original_starts', ()) if fits(old_offset + end)]
        ids = [*layout.get('borrowed_ids', ()), *delivered_originals]
        return {'chapters': delivered_chapters, 'originals': list(dict.fromkeys(ids))}

    def draw_engine(self):
        """Who draws: 'codex'. 'gpt_web' (GPT through the ChatGPT website) is switched off: the site's bot check
        caught it on 2026-10-27 and the user does not want to risk the account. The code stays, unused."""
        return 'codex' if not GPT_WEB_ENABLED else (self.net._meta('draw_engine') or 'codex')

    def set_draw_engine(self, engine):
        if engine not in ('codex', 'gpt_web'):
            raise ValueError('没有这种画图方式。')
        self.net._set_meta('draw_engine', engine)

    def _reference(self, task, text):
        """((name, bytes, kind), what it is) to draw from, or None."""
        item = None
        if task:  # continuing a drawing: its latest version
            versions = [i for i in self.gallery.all() if i['task'] == task['id']]
            item = versions[0] if versions else None
            about = f"上一版（第 {item['version']} 版）" if item else ''
        # An earlier finished picture ("上次那条龙再做一张") is no longer guessed from words (user decision 2026-10-29):
        # the member looks it up (<取图>{"找":…}) and names it in her drawing request ("参考"), which the user approves.
        if not item:
            return None
        try:
            raw, mime = self.gallery.picture(item['id'])
        except KeyError:
            return None
        return (item['name'], raw, 'png' if mime == 'image/png' else 'jpg'), about

    def finalize_picture(self, item_id):
        """定稿: the task is done. The picture goes into the bound project; the drawing keeps one summary (what was
        asked, in order; how it was finally drawn; where the picture is), which finding by description reads."""
        item, task = self.gallery.finalize(item_id)
        saved = ''
        if self.project() and item['full']:
            raw, _ = self.gallery.picture(item_id)
            folder = pathlib.Path(self.project()) / 'assets' / 'leswi'
            folder.mkdir(parents=True, exist_ok=True)
            target = folder / f"{safe_name(modes.subject(task['subject']))[:30]}-第{item['version']}版.png"
            target.write_bytes(raw)
            saved = str(target)
            self.gallery.mark_saved(item_id, saved)
        title = modes.subject(task['subject'])[:30] + '（定稿）'
        body = ('用户的要求（按顺序）：' + '；'.join(r[1] for r in task['requests'])
                + f"。最终画法：{item['description'] or '（没有说明）'}。图：画廊第 {task['id']} 组第 {item['version']} 版，缩略图一直保留"
                + (f'，原图已存到 {saved}' if saved else '') + '。')
        self.gallery.set_task_summary(task['id'], title + '：' + body)
        return {'item': self.gallery.item(item_id), 'saved_to': saved}

    def gallery_maintain(self):
        """30-day expiry, the size cap, and a reminder a few days before pictures expire."""
        result = self.gallery.maintain(self.net.setting('gallery_mb') * 1024 * 1024)
        if result['reminders']:
            unsaved = [i for i in result['reminders'] if i['final'] and not i['saved_to']]
            self.on_event('notice', {'text': f"画廊里有 {len(result['reminders'])} 张图 3 天后只留缩略图"
                                             + (f"，其中 {len(unsaved)} 张定稿还没存进项目或另存" if unsaved else '')
                                             + '。想留原图的话，点它的“收藏”或“另存…”。'})
        return result

    def _save_generated_picture(self, state, original, picture):
        name, raw, _ = picture
        text = self.net.care_original_text(original)
        with self.gallery.lock:
            if state['task'] is None:
                state['task'] = self.gallery.start_task(text, original, text)
        items = self.gallery.add(state['task'], None, [(name, raw)], text)
        state['ids'].extend(item['id'] for item in items)
        self.on_event('gallery_ready', {'lane': chapters.lane_of(self.net, original)})

    def _picture_options(self, member, entry, stats, options):
        connector = self.members[member]
        if not isinstance(connector, CLIConnector) or not connector.can_draw:
            return
        if entry.get('drawn') is None:
            options['collected'] = stats.setdefault('drawn', [])
        if original := entry.get('since'):
            state = stats['early_gallery'] = entry.setdefault('early_gallery', {'task': entry.get('drawing_task'), 'ids': []})
            options['on_drawn'] = lambda picture: self._save_generated_picture(state, original, picture)

    def _collect_chat_pictures(self, member, call, stats):
        # Claude shares the connector class, and must not take or clear Codex's folder.
        connector = self.members[member]
        collector = getattr(connector, 'take_drawn', None)
        if call['drawn'] is None and collector and getattr(connector, 'can_draw', False) and not isinstance(connector, CLIConnector):
            collector(call['started'], stats.setdefault('drawn', []))

    def _link_round_pictures(self, task, user_id, reply_id, pictures, early, shown):
        task = task or early.get('task')
        if pictures and task is None:
            task = self.gallery.start_task(shown[:200], user_id, self.net.care_original_text(user_id) if user_id else shown)
        ids = early.get('ids', ())
        gallery = self.gallery.link_reply(ids, reply_id, shown) if ids else []
        if pictures and task:
            gallery.extend(self.gallery.add(task, reply_id, pictures, shown))
        return gallery

    # ----- skills (skills.py) -------------------------------------------------------------------------
    def _skill_blocks(self, member, uses, new_skills, user_id):
        """A member's new skill waits for the user's approval; a request to use one that costs the user's quota
        (drawing) becomes a question in the window. Nothing runs before the user answers (user decision)."""
        for value in new_skills:
            try:
                self.skills.add_from_member(member, value.get('名称'), value.get('说明', ''), value.get('内容', ''))
                self.on_event('notice', {'text': f"{self.label(member)} 写了一个新技能「{str(value.get('名称'))[:40]}」，"
                                                 '在设置的"技能"里，你同意后大家才能用。'})
            except ValueError as exc:
                self.on_event('notice', {'text': f'{self.label(member)} 想写的技能没有存下：{exc}'})
        for value in uses:
            skill = self.skills.find(value.get('技能'))
            if not skill or not skill['runner']:
                continue  # know-how skills are simply followed; only a runner skill is something Leswi does
            request = str(value.get('请求', '')).strip()[:1000]
            if not request:
                continue
            try:
                count = max(1, min(modes.MAX_AT_ONCE, int(value.get('张数') or 1)))
            except (TypeError, ValueError):
                count = 1
            drawers = self.drawers()
            if not drawers:
                self.on_event('notice', {'text': f'{self.label(member)} 想画一张图，但现在没有能画图的成员或插件。'})
                continue
            rid = uuid.uuid4().hex
            # The pictures the user pasted travel with the request: after 同意 the drawing is a new message without them.
            source, pictures = self._recent_pictures(user_id)
            references = self._request_references(member, value.get('参考'))
            self.skill_requests[rid] = {'id': rid, 'member': member, 'label': self.label(member), 'skill': skill['name'],
                                        'request': request, 'count': count, 'user_id': user_id,
                                        'pictures_from': source, 'pictures': [p['name'] for p in pictures],
                                        'references': [picture_key(k) for k in references],
                                        'space': self.space_id,  # its line ids and pictures are this space's
                                        'drawers': [{'id': d, 'label': self.label(d)} for d in drawers]}  # the user picks who draws
            if background_draw.available(self, member, drawers):
                self.skill_requests[rid].update(background=True, choose=value.get('需选图') is True,
                                                 lane=chapters.lane_of(self.net, user_id), project=self.project(),
                                                 origin=(self._task_entry(member) or {}).get('execution_id'),
                                                 drawers=[{'id': 'codex', 'label': self.label('codex')}])
            self.on_event('skill_request', self.skill_requests[rid])

    def skill_request_cards(self):
        """The drawing requests of the space open here; one asked elsewhere waits for the user back there."""
        with self.busy_lock:
            return [r for r in self.skill_requests.values() if r.get('space', self.space_id) == self.space_id]

    def skill_request(self, rid):
        """The waiting request, if it was asked in the space open here (Codex review 2026-11-22)."""
        with self.busy_lock:
            req = self.skill_requests.get(rid)
            if not req:
                raise KeyError('这个请求已经处理过了。')
            if req.get('space', self.space_id) != self.space_id:
                raise ValueError('这个画图申请是在别的空间提的，回到那个空间再点。')
            return dict(req, space=self.space_id)

    def answer_skill(self, rid, accept, drawer=None):
        """The user's answer to a member's request, and who draws it (the user's pick, else the default).
        Blocking when accepted (the window starts it with _space_thread: the space stays until the drawing is done).
        Only in the space it was asked in (Codex review 2026-11-22): its pictures and line ids are that space's."""
        with self._holding_space():
            with self.busy_lock:
                req = self.skill_request(rid)
                if req.get('status'):
                    raise KeyError('这个请求已经处理过了。')
                if accept and req.get('background'):
                    self.skill_requests[rid] = req
                    background_draw.update(self, req, 'drawing')
                else:
                    self.skill_requests.pop(rid)
            if not accept:
                self.on_event('notice', {'text': f"没有画。{req['label']} 的画图申请已取消。"})
                return {}
        if req.get('background'):
            return background_draw.run(self, req)
        drawers = self.drawers()
        if not drawers:
            raise RuntimeError('现在没有能画图的成员或插件。')
        chosen = drawer if drawer in drawers else drawers[0]
        text = f"同意了 {req['label']} 的画图申请：{req['request']}" + (f"（画{req['count']}张）" if req['count'] > 1 else '')
        attachments = self._skill_references(req)
        job = {'id': rid, 'member': chosen, 'stopped': False}
        with self.draw_ready:
            self.draw_queue.append(job)
            self.draw_ready.notify_all()
            if sum(not item.get('background') for item in self.draw_queue) > 1 or chosen in self.busy:
                self.on_event('notice', {'text': '画图申请已排队，会在前面的任务结束后继续。'})
            self.draw_ready.wait_for(lambda: job['stopped']
                                    or next(item for item in self.draw_queue if not item.get('background')) is job)
        try:
            if job['stopped']:
                return {}
            return self.send(text, attachments=attachments, way=('draw', [chosen]), fresh=True, _approved_draw=job,
                             lane=chapters.lane_of(self.net, req.get('user_id')))
        finally:
            with self.draw_ready:
                self.draw_queue.remove(job)
                self.draw_ready.notify_all()

    def _skill_references(self, req):
        pictures, named = [], []
        for key in picture_keys(req.get('references', []))[0]:  # the ones the member named come first
            try:
                pictures.append(self._reference_attachment(key))
                named.append(picture_key(key))
            except (KeyError, OSError, ValueError, RuntimeError):
                self.on_event('notice', {'text': f'申请里写的参考图 {picture_key(key)} 现在取不到了，没有带上，也没有拿别的图代替。'})
        if named:
            self.on_event('notice', {'text': '带上了申请里写的参考图：' + '、'.join(named)})
        pasted = []
        for p in self.files_for(req['pictures_from']) if req.get('pictures_from') else []:
            if p['image'] and p['name'] in req.get('pictures', []):
                try:
                    name, raw = self.read_file(req['pictures_from'], p['index'])
                    pasted.append(Attachment(name, raw, image_kind(raw)))
                except (KeyError, ValueError):
                    continue
        if pasted:
            self.on_event('notice', {'text': '带上了你前面贴的参考图：' + '、'.join(a.name for a in pasted)})
        return pictures + pasted

    def answer_draw_sample(self, rid, picture, *, cancel=False):
        with self.busy_lock:
            req = self.skill_request(rid)
            if req.get('status') != 'choose':
                raise ValueError('这组样图还没有进入待选状态。')
            if cancel and picture is None:
                self.keep_notice('已取消选图，原图留在画廊。', after=req['reply'], lane=req['lane'])
                background_draw.update(self, req, 'discarded')
                return
            if cancel or type(picture) is not int or picture not in req.get('results', ()):
                raise ValueError('请从这次生成的样图里选择。')
            if not self.gallery.item(picture)['full']:
                raise ValueError('这张样图的原图已清理。')
            background_draw.deliver(self, req, [picture])
            background_draw.update(self, req, 'done')

    MAX_REFERENCES = 2  # pictures a drawing request may name as its reference ("参考")

    def _request_references(self, member, value):
        """The pictures a member named in a drawing request ("参考":"画廊7" or "图12-1"), checked now; a number that
        names nothing is told to the user and dropped, never replaced by another picture."""
        if value is None:
            return []
        keys, bad = picture_keys(value)
        found = []
        for key in keys:
            try:
                self._picture_line(key)
            except (KeyError, ValueError):
                bad.append(picture_key(key))
                continue
            found.append(key)
        who = self.label(member)
        if bad or not isinstance(value, (str, int, list)):
            self.on_event('notice', {'text': f'{who} 申请里写的参考图' + ('：' + '、'.join(bad) if bad else '')
                                             + ' 找不到，不会带上，也不会拿别的图代替。'})
        if len(found) > self.MAX_REFERENCES:
            self.on_event('notice', {'text': f'{who} 申请里写了 {len(found)} 张参考图，最多带 {self.MAX_REFERENCES} 张，没带上：'
                                             + '、'.join(picture_key(k) for k in found[self.MAX_REFERENCES:])})
            found = found[:self.MAX_REFERENCES]
        return found

    def _reference_attachment(self, key):
        """A numbered picture as an attachment of the drawing message: the full image when it is still kept."""
        if key[0] == 'kept':
            name, raw = self.read_file(key[1], key[2])
        else:
            raw, _ = self.gallery.picture(key[1])
            name = self.gallery.item(key[1])['name']
        return Attachment(name, raw, image_kind(raw))

    RECENT_PICTURES = 6  # how far back (messages, anyone's) a drawing request looks for the user's pasted pictures

    def _recent_pictures(self, user_id):
        """(original id, [kept image files]) of the user's latest message with pictures, up to the one that led to
        the request and no more than a few messages back; (None, []) when there is none."""
        if not user_id:
            return None, []
        with self.net.lock:
            rows = self.net.db.execute('SELECT id, speaker FROM originals WHERE id<=? AND lane=(SELECT lane FROM originals '
                                       'WHERE id=?) ORDER BY id DESC LIMIT ?',  # in its side thread only (lanes.py)
                                       (int(user_id), int(user_id), self.RECENT_PICTURES)).fetchall()
        for oid, speaker in rows:
            if speaker != 'user':
                continue
            pictures = [f for f in self.files_for(oid) if f['image']]
            if pictures:
                return oid, pictures
        return None, []
