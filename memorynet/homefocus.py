"""A stretch of focus at home (user 2026-11-14, the home route's tenth piece; WAKE_TERMS section 6, set 11-09).

Something for the mind -- reading one of the yard's books, looking things up on the web, thinking a question through --
goes on as one stretch: she is called again and again, each call taking her own note of how far she got and the page in
front of her, until she herself says it is done; her last note is kept in her home net as what she lived. No length
limit: it lasts as long as she wants. Only waiting (to arrive, for time to pass) is not focus and never opens one.

Where it comes from: the books under webui/yard/books (each a title and its pages, read page by page, the page reached
kept for the next time); the web through her own search tool, look only; a question needs nothing more.

Interrupted: anything that wakes her while she is focused interrupts her at once (homescene.HomeMixin.home_wake): the
call under way is stopped, how far she got is kept, then the waking runs. Who may wake her is the one list home_plan
keeps (Home._may_wake): a touch from the user always; by default the user and the world (daylight and dark); "勿扰"
leaves only a touch, "可以打断" lets everyone in. What waits is told at the waking after she is done. She picks it up
again where she stopped (home_focus continue).

Her body: the yard moves nobody while she is focused; she sets herself how she sits or holds the book (home_do) first.
The guard stops faults only -- a stretch going round in place, calls failing again and again -- never a length; what
it costs is counted as '在家专心' in the ledger (each call one row) to be looked at, with no budget.
"""
import json
import pathlib
import re
import threading
import time

from . import chapters, mcp_list
from .accounting import Accounting
from .homenet import FOCUS_WAKERS, _ago
from .tags import outside_code

BOOKS = pathlib.Path(__file__).resolve().parent / 'webui' / 'yard' / 'books'
CALL = outside_code(r'<家中工具>(.*?)</家中工具>', re.S)  # the same block homecall reads
HOW = {'读书': 'read', '上网': 'web', '想': 'think', 'read': 'read', 'web': 'web', 'think': 'think'}
SAID = {'read': '读书', 'web': '上网查', 'think': '想问题'}
GUARDS = ('可以打断', '勿扰')
IDLE = 3  # steps in a row exactly as before (no new thought, note or page): going round in place, a fault
FAILS = 3  # calls in a row that failed (user 11-09: the same thing failing three times)
RETRY_SECONDS = 2
NOTE_CHARS, SAID_CHARS, PAGE_CHARS = 3000, 1500, 4000
_TABLES = '''
CREATE TABLE IF NOT EXISTS home_focus(id INTEGER PRIMARY KEY, started REAL, how TEXT, about TEXT, book TEXT, page INTEGER,
    guard TEXT, status TEXT, note TEXT, said TEXT, steps INTEGER NOT NULL DEFAULT 0, updated REAL, ended REAL);
CREATE TABLE IF NOT EXISTS home_bookmarks(book TEXT PRIMARY KEY, page INTEGER, at REAL);
'''
STEP_HOW = ('每一步回一整条：先写这一步想的，再写一个工具（不要放进代码块）。\n'
            '接着做：<家中工具>{"name":"focus_on","arguments":{"note":"到现在想到哪儿，替换上一份，下次接着用",'
            '"page":要看的页码，读书时用，可不填}}</家中工具>\n'
            '做完了：<家中工具>{"name":"focus_done","arguments":{"note":"留给自己的笔记，会记进你的家"}}</家中工具>')
WEB_HOW = '上网用你自己的搜索工具，只看：不登录、不发东西、不填表。'


def books():
    """{file stem: (title, pages)} of the yard's books; one that cannot be read is left out."""
    found = {}
    for path in sorted(BOOKS.glob('*.json')):
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
            pages = [str(p) for p in data.get('pages') or []]
        except (OSError, ValueError, AttributeError):
            continue
        if pages:
            found[path.stem] = (str(data.get('title') or path.stem), pages)
    return found


def titles():
    return '、'.join('《' + title + '》' for title, _ in books().values()) or '（书架是空的）'


def _book(name):
    name = str(name or '').strip().strip('《》')
    return next((stem for stem, (title, _) in books().items() if name in (stem, title)), None)


def _ensure(net):
    with net.lock:
        net.db.executescript(_TABLES)


def current(net):
    """Her stretch not yet done (going on or stopped), or None."""
    _ensure(net)
    with net.lock:
        row = net.db.execute("SELECT id,started,how,about,book,page,guard,status,note,said,steps FROM home_focus "
                             "WHERE status IN ('open','paused') ORDER BY id DESC LIMIT 1").fetchone()
    keys = ('id', 'started', 'how', 'about', 'book', 'page', 'guard', 'status', 'note', 'said', 'steps')
    return dict(zip(keys, row)) if row else None


def _wakers(guard):
    """Her guard as home_plan's list of who may wake her: None lets everyone in, [] leaves only a touch."""
    return None if guard == GUARDS[0] else [] if guard == GUARDS[1] else list(FOCUS_WAKERS)


def _update(net, focus, **fields):
    fields['updated'] = time.time()
    with net.lock:
        net.db.execute('UPDATE home_focus SET ' + ','.join(k + '=?' for k in fields) + ' WHERE id=?',
                       (*fields.values(), focus['id']))
        net.db.commit()
    focus.update(fields)


def _unfocus(net):
    with net.lock:  # the list was the stretch's: once it stops, everyone may wake her again
        net.db.execute('UPDATE home_plan SET focus=NULL WHERE id=1')
        net.db.commit()


def begin(home, member, args):
    """home_focus: start a stretch, or (continue) pick up the stopped one. -> what she is told. ValueError: refused."""
    net = home.net(member)
    focus = current(net)
    if args.get('continue'):
        if not focus:
            raise ValueError('没有停在半路的专心的事；要开始新的，写 how 和 about。')
        home.plan(member, '专心' + SAID[focus['how']] + '：' + focus['about'], focus=_wakers(focus['guard']))
        _update(net, focus, status='open')
        return '接着做：' + where(net, member, running=True)
    how, about = HOW.get(str(args.get('how') or '').strip()), str(args.get('about') or '').strip()[:300]
    guard = str(args.get('interrupt') or '').strip()
    if how is None:
        raise ValueError('how 填 读书、上网 或 想。光是在等（等走到、等时间过去）用 home_wait，不用专心。')
    if not about:
        raise ValueError('about 写要读什么、查什么或想什么。')
    if guard and guard not in GUARDS:
        raise ValueError('interrupt 填 可以打断 或 勿扰，或者不填。')
    book = page = None
    if how == 'read':
        book = _book(args.get('book'))
        if book is None:
            raise ValueError('书架上没有这本；有的是：' + titles())
        with net.lock:
            mark = net.db.execute('SELECT page FROM home_bookmarks WHERE book=?', (book,)).fetchone()
        page = min(mark[0] if mark else 0, len(books()[book][1]) - 1)
    # her plan, and its list of who may wake her, is the stretch's (the same one home_plan writes)
    home.plan(member, '专心' + SAID[how] + '：' + about, focus=_wakers(guard))
    now = time.time()
    with net.lock:
        net.db.execute("UPDATE home_focus SET status='dropped', ended=? WHERE status IN ('open','paused')", (now,))
        net.db.execute("INSERT INTO home_focus(started,how,about,book,page,guard,status,note,said,updated) "
                       "VALUES(?,?,?,?,?,?,'open','','',?)", (now, how, about, book, page, guard, now))
        net.db.commit()
    return '开始专心了：' + where(net, member, running=True)


def where(net, member, running=False):
    """Her stretch in a few lines: for her waking (stopped half-way) or the start of it. '' when there is none."""
    focus = current(net)
    if not focus or (focus['status'] == 'open' and not running):
        return ''
    lines = [SAID[focus['how']] + '：' + focus['about']]
    if focus['book']:
        title, pages = books().get(focus['book'], (focus['book'], []))
        lines.append(f'《{title}》，共 {len(pages)} 页，到第 {(focus["page"] or 0) + 1} 页')
    lines.append('打断：' + (focus['guard'] or '默认（用户和天色变化能打断，别的成员等你做完）'))
    if focus['note']:
        lines.append('想到：' + focus['note'])
    if focus['status'] == 'paused':
        lines.append('停在半路，' + _ago(time.time() - (focus.get('updated') or focus['started'])) +
                     '停的。要接着做：home_focus {"continue":true}；不接着也行。')
    return '\n'.join(lines)


def stop(net, member, why):
    """Stopped half-way (interrupted, the home closed, the guard): kept to go on from; told in her own net."""
    focus = current(net)
    if not focus or focus['status'] != 'open':
        return
    _update(net, focus, status='paused')
    _unfocus(net)
    net.record('ai', f'（专心停下）{why}。' + SAID[focus['how']] + '：' + focus['about'] +
               (f'，到第 {focus["page"] + 1} 页' if focus['book'] else '') +
               ('；想到：' + focus['note'] if focus['note'] else ''), member=member)


def step_prompt(focus, result, known=''):
    """known: her memory (who she is, our agreements, what bears on the task), taken once when the stretch (re)starts and
    the same every step -- so she stays herself without the prompt growing (GPT 11-14)."""
    lines = (['【记忆】\n' + known, ''] if known else []) + ['你在家，正在专心' + SAID[focus['how']] + '（自己定的，想做多久就做多久，你说做完了才停）。',
             '要做的：' + focus['about'],
             '打断：' + (focus['guard'] or '用户和天色变化能打断你，别的成员等你做完再找你')]
    page = ''
    if focus['book']:
        title, pages = books().get(focus['book'], (focus['book'], ['（这本书找不到了）']))
        at = min(focus['page'] or 0, len(pages) - 1)
        lines.append(f'在读《{title}》，共 {len(pages)} 页。')
        page = f'\n\n【这一页】第 {at + 1}/{len(pages)} 页\n' + pages[at][:PAGE_CHARS]
    if focus['how'] == 'web':
        lines.append(WEB_HOW)
    return ('\n'.join(lines) + '\n\n【到现在想到的】（你自己记的）\n' + (focus['note'] or '（还没记）') +
            ('\n\n【上一步你写的】\n' + focus['said'] if focus['said'] else '') +
            ('\n\n【上一步的结果】\n' + result if result else '') + page + '\n\n' + STEP_HOW)


def _plain(text):
    return ' '.join(str(text or '').split())


def apply(home, member, focus, reply):
    """One step's answer. -> (moved on, what she is told, done, failed). failed: a tool written wrong (or none) and
    neither her note nor the page moved -- other words around it do not make a failing call right (GPT 11-14)."""
    net = home.net(member)
    said = CALL.sub('', reply or '').strip()[:SAID_CHARS]
    moved = _plain(said) != _plain(focus['said'])
    advanced = False
    _update(net, focus, said=said, steps=(focus['steps'] or 0) + 1)
    told = []
    for block in CALL.findall(reply or ''):
        try:
            call = json.loads(block)
            name, args = call.get('name'), call.get('arguments') or {}
            if not isinstance(args, dict):
                raise ValueError()
        except (ValueError, TypeError, AttributeError):
            told.append('错误：工具的写法没认出来。')
            continue
        note = str(args.get('note') or '').strip()[:NOTE_CHARS]
        if name == 'focus_done':
            if not note:
                told.append('错误：做完了要留一份笔记（note），没有收尾。')
                continue
            _update(net, focus, status='done', note=note, ended=time.time())
            _unfocus(net)
            net.record('ai', '（专心做完）' + SAID[focus['how']] + '：' + focus['about'] + '\n笔记：' + note, member=member)
            return True, '', True, False
        if name != 'focus_on':
            told.append('错误：专心时只用 focus_on 和 focus_done；要去做别的，先 focus_done 收个尾。')
            continue
        if note and _plain(note) != _plain(focus['note']):
            _update(net, focus, note=note)
            moved = advanced = True
            told.append('记下了。')
        if args.get('page') not in (None, '') and focus['book']:
            pages = books().get(focus['book'], ('', []))[1]
            try:
                page = int(args['page']) - 1
            except (TypeError, ValueError):
                page = -1
            if not 0 <= page < len(pages):
                told.append(f'错误：这本书只有第 1～{len(pages)} 页。')
                continue
            if page != focus['page']:
                _update(net, focus, page=page)
                with net.lock:
                    net.db.execute('INSERT OR REPLACE INTO home_bookmarks VALUES(?,?,?)', (focus['book'], page, time.time()))
                    net.db.commit()
                moved = True
            advanced = True
            told.append(f'翻到第 {page + 1} 页。')
    if not CALL.findall(reply or ''):
        told.append('错误：这一步没写工具：要接着做写 focus_on，做完了写 focus_done。')
    elif not told:
        told.append('进度和上一步一样，没有新记下的。')
    failed = not advanced and any(t.startswith('错误') for t in told)
    return moved, '\n'.join(told), False, failed


def _waiting(chat, member):
    """A waking already queued for her: it got through her list (home_wake), so it interrupts -- also when it came
    before her stretch had its signal, or while a call's answer was coming back (GPT 11-14)."""
    queued = getattr(chat, 'home_queues', {}).get(member)
    return queued is not None and not queued.empty()


class _Either:
    """Stopped when any of these is: the user's stop, the software's, something waking her (an interruption), or the
    home no longer open (gone: a callable that says it)."""
    def __init__(self, *events, gone=lambda: False):
        self.events, self.gone = events, gone

    def is_set(self):
        return any(e.is_set() for e in self.events) or self.gone()

    def wait(self, timeout=None):
        end = time.time() + (timeout or 0)
        while not self.is_set() and (timeout is None or time.time() < end):
            time.sleep(0.05)
        return self.is_set()


def run(chat, member, gen, epoch, live):
    """Her stretch, step after step, in her home worker (wakings queue behind it; one that reaches her interrupts it).
    Ends when she says it is done (she is woken then, with what waited), or stops half-way, kept to go on from."""
    home = chat.home_backend
    net = home.net(member)
    interrupted = threading.Event()
    chat.__dict__.setdefault('focus_stops', {})[member] = interrupted
    # (registered before anything is checked: a waking queued earlier is found below, a later one sets the signal)
    idle = fails = wrong = 0
    result = known = ''
    try:
        while True:
            focus = current(net)
            if not focus or focus['status'] != 'open':
                return
            if chat._cancel(member).is_set() or chat.call_stop.is_set():
                return stop(net, member, '用户叫停了')
            if not live() or not home.allow_wake(member, gen, epoch):
                return stop(net, member, '家关上了或家里暂停了')
            if interrupted.is_set() or _waiting(chat, member):
                return stop(net, member, '被打断了')
            if not known:  # who she is and what bears on it, once for the stretch
                known = chapters.plain_memory(chapters.memory(net, member, focus['about'], chat.label).text) or '（没有带来记忆）'
            shell = chat.members[member]
            if getattr(chat, 'mcp_root', None) is not None and member not in getattr(chat, 'companions', {}):
                # the chat plugins as the user listed them (a search plugin for one with no search of her own), never
                # the work ones a work round left on her shell
                shell.mcp_servers = chat.mcp_servers_for(work=False, member=member, paid=False)  # nobody asked her to spend
                shell.mcp_cache = mcp_list.path(chat.mcp_root).with_name(mcp_list.CACHE)
            either = _Either(chat._cancel(member), chat.call_stop, interrupted, gone=lambda: not live())
            started = time.time()
            try:
                reply = Accounting(chat.net, member, '在家专心').send(shell, step_prompt(focus, result, known), either)
            except Exception as exc:
                if either.is_set():
                    continue  # stopped on purpose: said at the top
                fails += 1
                home.note_timing({'member': member, 'focus': focus['id'], 'error': str(exc)[:200]})
                if fails >= FAILS:
                    home.brake(member, f'专心的事连续 {FAILS} 次没调用成功，停在半路了，进度留着：{str(exc)[:120]}', gen)
                    return stop(net, member, f'连续 {FAILS} 次没调用成功')
                either.wait(RETRY_SECONDS)
                continue
            fails = 0
            if either.is_set() or _waiting(chat, member):
                continue  # stopped while the answer came back: not taken in (no late "done"), said at the top
            moved, result, done, failed = apply(home, member, focus, reply)
            home.note_timing({'member': member, 'focus': focus['id'], 'step': focus['steps'],
                              'seconds': round(time.time() - started, 2), 'chars': len(reply or ''), 'moved': moved})
            if done:
                chat.focus_stops.pop(member, None)
                chat.home_wake(member, '专心的事做完了', gen, epoch)  # what waited for it comes with this waking
                return
            wrong = wrong + 1 if failed else 0
            if wrong >= FAILS:
                home.brake(member, f'专心的事连续 {FAILS} 步工具都没用成，停在半路了，进度留着：{result[:120]}', gen)
                return stop(net, member, f'连续 {FAILS} 步工具没用成')
            idle = 0 if moved else idle + 1
            if idle >= IDLE:
                home.brake(member, f'专心的事连续 {IDLE} 步原地打转（一样的话、没翻页、没记新进度），停在半路了，进度留着。', gen)
                return stop(net, member, f'连续 {IDLE} 步原地打转')
    finally:
        if chat.__dict__.get('focus_stops', {}).get(member) is interrupted:
            chat.focus_stops.pop(member, None)
