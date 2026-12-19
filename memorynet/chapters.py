"""Chapters and bookmarks: the chat itself is the memory (user decisions 2026-10-31, the new-architecture copy).

A round is one user message and the replies to it. Rounds are grouped into chapters; each chapter carries one
bookmark: a short stage summary (a title with words one would search for, what was covered with every list item
kept, the outcome). A member reads bookmarks to know what happened, and opens a chapter to read the words as they
were said ("书签是一个小阶段总结，内部聊天记录就是细节").
- Originals are never copied or changed: a chapter only lists its rounds, and can be rebuilt at any time.
- The caretaker places rounds and writes bookmarks in the background, never on the reply path.
- Who took part is counted by the software from the record, never written by a model. A bookmark names people
  only by name, never 你/我/她, and never says what anyone is like: it describes the matter, not the people.
- Roads between chapters are only meaningful ones: continues (one led into the next), same (the same matter taken
  up again), supersedes (a later chapter's decision overturned one made here). Similarity finds, it never links.
- Delivery has quotas so the old cannot crowd out the new and what is still in use stays: newly lit first, then
  chapters in use (by the round they were last used, not by age), then roads as titles; what did not fit is
  counted, never dropped in silence.
"""
import datetime
import json
import re

from . import lane_background as begun, life_chapters as daily, own as own_store, prompt_locale as en
from .lanes import (entry_lane, finished_rounds, hidden, lane_of, lane_of_chapter, last_answers, light, lit_chapters, previous_user,  # noqa: F401
                    recent_rounds, round_of, round_originals, rounds_of, span_originals, user_spoke, where as lanes_where)  # (chapters.*)
from .net import Context, containers_open, on_open, on_record
from .textindex import chapter_hits, compact_summary, count_variants, index_text, keyword_hits, literal_pattern, rank_hits, tokens

GAP_SECONDS = 3 * 3600   # a pause this long always starts a new chapter
MAX_ROUNDS = 12          # a chapter this long is closed; talk goes on in the next one ("continues")
# Nor longer than this in words (user, 2026-10-31: one matter can run to 120,000 characters with different details):
# the chapter being talked about is sent whole, so its length is the length of every prompt.
CHAPTER_CHARS = 15000
# Cosine of a round to the round before it, at or above: the same chapter. Calibrated 2026-10-31 with the real embedding
# model on 396 rounds of the work chat against 87 reference chapters: boundaries within one round agree 81% (0.50 against
# the chapter's average agreed 38%). Same chapter neighbours median 0.78, across chapters 0.61.
SAME_TOPIC = 0.64
SAME_MATTER = 0.78       # a new chapter this close to an older one (not the one just before): "same"
# A round whose words run shorter than this ("可以 开始吧") carries too little meaning to be compared: it stays in the
# current chapter unless the pause cut it (user, 2026-11-19, after chapter 543 was a lone "可以 开始吧" with no outcome).
SHORT_ROUND = 12
ROUND_CHARS = 1500       # how much of a round decides where it goes
BOOKMARK_CHARS = 4500    # how much of a chapter the bookmark writer reads (with the rules, it fits 8192 tokens)
IN_USE_TURNS = 6         # a chapter used within this many turns is "in use"
NEW_SLOTS, USED_SLOTS, ROAD_SLOTS = 4, 3, 2
RELATED_MAX = 3          # "相关" roads the caretaker may give one chapter
CANDIDATE, CONFIRMED, REJECTED, UNSURE = 'candidate', 'confirmed', 'rejected', 'unsure'  # an overturn's state
# Who writes bookmarks (user decision 2026-10-31, after a blind comparison on 69 chapters against the words): an online
# model, fresh and with no memory. It won 65 to 1 against the local 4B (outcome accuracy 1.97 against 0.93 of 2; one
# false "定了" against 47; overturns 6 right of 8 against 2 of 57), so its overturns stand without a judge, and the
# local model no longer writes bookmarks (it still places rounds by meaning). A one-line summary of 80-100 characters
# is what the opening shows; the whole bookmark comes when she opens the chapter.
LINE_CHARS = (80, 100)


class NoWriter(RuntimeError):
    """No online member is connected at all (not merely busy or offline): the local model writes the bookmark."""


class Busy(RuntimeError):
    """Every member who could write is answering the user right now: try again soon, nothing failed."""


GIVE_UP = 5           # a chapter whose bookmark came back unusable this many times is left until it changes
BUSY_WAIT = 30        # seconds to wait when every writer is busy
OFFLINE_WAIT = 600    # seconds to wait when the writers fail (offline, no key, out of quota)


OPEN_CHARS = 8000        # one opened chapter, at most (the newest rounds kept when longer)
ROAD_NAMES = {'continues': '接着', 'same': '同一件事', 'supersedes': '推翻了', 'part': '同一件事的另一段'}

BOOKMARK_PROMPT = '''你是目录整理员，只写目录，不回答问题。下面是一段群聊的原话（用户和几位 AI 成员），给这一段写一张书签。
只输出一个 JSON：{{"标题":"二十字以内，用以后会搜的具体词：功能名、文件名、问题名","讲了":["讨论的每件事一项；原文列了清单就逐项写出名目，不能写成'列出几项'"],"结果":"定下了什么、没定什么、交给谁做；没有结果就写'未定'，并写出没定的是什么","一句话":"80到100字（英文约35到45词），交代定了什么、还没定什么、谁去做","推翻":[{{"章":前面某章的编号,"改了什么":"一句话"}}],"相关":[{{"章":前面某章的编号,"为什么":"一句话"}}],"注意事项":[{{"错":"出了什么错、踩了什么坑","原因":"为什么","解决":"后来怎么解决的","原话":[原话编号]}}]}}
规矩：只写事，不写人怎么样；不用"你""我""她""他"，提到人只用名字；不写感受，不评价；不编原文里没有的。用户没明确同意的，不写成"定了"；只是某个成员的建议，写成谁建议的。按本章讨论的主要语言写一份，混写时以用户说明为准，代码、文件名、版本号、编号保持原样。
"注意事项"：这一段里真出过的错、踩过的坑，最多 3 条，下次遇到同样的事该先知道的。原因要原话里查清了才写，没查清写"原因未查清"；没解决写"还没解决"；"原话"写出错和查清原因那几句的编号（原话前面 # 后的数）。没有就写 []。
"推翻"和"相关"都只看下面列出的前面几章：
- "推翻"：先看这一段自己有没有定下结论；没定下，就写 []。定下了，而且明确改掉了其中某章定下的结论（比如那章定了用 JSON，这里改成 SQLite），才写进去；只是接着做、补充，或者拿不准，就写 []。
- "相关"：不是推翻，但想起这一段就该想到那一章（同一个问题又冒出来、用到了那章定的东西、原因相通），最多 3 条，每条写清为什么；只是用了相同的词不算。没有就写 []。
例：原话里用户问存档为什么老坏（#41），Codex 查了 save.py 说写完没关文件，建议先写临时文件再替换（#42），用户说就这么办；前面第 9 章讲过存档前先备份 →
{{"标题":"存档损坏：save.py 写完不关文件","讲了":["存档为什么老坏","save.py 写完没关文件","先写临时文件再替换"],"结果":"定了先写临时文件再替换，Codex 去改","一句话":"存档老坏查出是 save.py 写完没关文件；用户同意改成先写临时文件再替换，交给 Codex 去改，改完还没验证过。","推翻":[],"相关":[{{"章":9,"为什么":"都是存档出问题，那章定了存档前先备份"}}],"注意事项":[{{"错":"存档老坏","原因":"save.py 写完没关文件","解决":"改成先写临时文件再替换，还没验证","原话":[41,42]}}]}}
例：前面第 12 章定了"存档用 JSON"，这一段用户说 JSON 写一半断电会坏、改用 SQLite，Claude 同意 →
{{"标题":"存档改用 SQLite","讲了":["JSON 写一半断电会坏","改用 SQLite"],"结果":"定了存档改用 SQLite","一句话":"用户因为 JSON 写一半断电会坏，决定存档从 JSON 改成 SQLite，Claude 同意；谁来改、旧存档怎么迁移还没定。","推翻":[{{"章":12,"改了什么":"存档从 JSON 改成 SQLite"}}],"相关":[],"注意事项":[]}}
English example: the user asks why saves break (#41); Codex checks save.py, says the file is never closed and suggests writing a temporary file first (#42); the user agrees; chapter 9 earlier settled backing up before saving →
{{"标题":"Save corruption: save.py never closes the file","讲了":["why saves break","save.py leaves the file open","write a temporary file, then replace"],"结果":"Agreed: temporary file first; Codex makes the change","一句话":"Saves broke because save.py never closed the file; the user agreed to write a temporary file first and replace, Codex makes the change, not yet verified.","推翻":[],"相关":[{{"章":9,"为什么":"also a save problem; that chapter settled backing up first"}}],"注意事项":[{{"错":"saves kept breaking","原因":"save.py never closed the file","解决":"write a temporary file first, then replace; not yet verified","原话":[41,42]}}]}}
English example: chapter 12 settled "saves use JSON"; here the user says JSON breaks when power fails mid-write and switches to SQLite; Claude agrees →
{{"标题":"Saves move to SQLite","讲了":["JSON breaks on power loss mid-write","switch to SQLite"],"结果":"Agreed: saves use SQLite","一句话":"Because JSON breaks on power loss mid-write, the user moved saves from JSON to SQLite and Claude agreed; who changes it and how old saves move is open.","推翻":[{{"章":12,"改了什么":"saves moved from JSON to SQLite"}}],"相关":[],"注意事项":[]}}
前面相关的几章（只用来判断"推翻"和"相关"）：
{earlier}
原话：
{text}'''


def ensure(db):
    """Additive tables only (made by this layer itself: as a container opens, net.on_open, and as this layer arrives for
    the containers opened before it, catch_up); older containers keep every row."""
    daily.ensure(db)
    db.execute('CREATE TABLE IF NOT EXISTS chapters(id INTEGER PRIMARY KEY, title TEXT NOT NULL DEFAULT \'\', '
               'covers TEXT NOT NULL DEFAULT \'[]\', outcome TEXT NOT NULL DEFAULT \'\', first_round INTEGER NOT NULL, '
               'last_round INTEGER NOT NULL, rounds INTEGER NOT NULL DEFAULT 0, written INTEGER NOT NULL DEFAULT 0, '
               'created TEXT NOT NULL, updated TEXT NOT NULL)')
    db.execute('CREATE TABLE IF NOT EXISTS chapter_rounds(chapter INTEGER NOT NULL, round INTEGER NOT NULL, '
               'PRIMARY KEY(chapter, round))')
    db.execute('CREATE INDEX IF NOT EXISTS chapter_rounds_round ON chapter_rounds(round)')
    db.execute('CREATE TABLE IF NOT EXISTS chapter_links(src INTEGER NOT NULL, dst INTEGER NOT NULL, kind TEXT NOT NULL, '
               'PRIMARY KEY(src, dst, kind))')
    db.execute('CREATE INDEX IF NOT EXISTS chapter_links_dst ON chapter_links(dst)')
    db.execute('CREATE TABLE IF NOT EXISTS chapter_light(chapter INTEGER PRIMARY KEY, lit_turn INTEGER NOT NULL, '
               'used_turn INTEGER NOT NULL DEFAULT -1, seq INTEGER NOT NULL DEFAULT 0)')
    # What each side thread lit (lanes.py, user decision 2026-11-19); the main lane keeps chapter_light as it was.
    db.execute('CREATE TABLE IF NOT EXISTS lane_light(lane TEXT NOT NULL, chapter INTEGER NOT NULL, lit_turn INTEGER NOT NULL, '
               'used_turn INTEGER NOT NULL DEFAULT -1, seq INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(lane, chapter))')
    db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS chapter_index USING fts5(words, content='', contentless_delete=1)")
    db.execute('CREATE INDEX IF NOT EXISTS originals_user ON originals(speaker, id)')
    # Rounds the user took out of the members' memory (user decision 2026-10-31): the words stay, as every original
    # does, and the user still sees them in the history; no member is ever shown them, in any way.
    db.execute("CREATE TABLE IF NOT EXISTS hidden_rounds(round INTEGER PRIMARY KEY, reason TEXT NOT NULL DEFAULT '')")
    # The words themselves are searchable too, not only bookmarks (2026-10-31): a detail a bookmark left out (an error
    # code, a file name) is still found, with the chapter it is in. Built in the background, rowid = original id.
    db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS original_index USING fts5(words, content='', contentless_delete=1)")
    # The caretaker's judgement that a later chapter changed an earlier one's conclusion; shown signed as its judgement.
    db.execute('CREATE TABLE IF NOT EXISTS chapter_overturns(later INTEGER NOT NULL, earlier INTEGER NOT NULL, '
               "what TEXT NOT NULL DEFAULT '', PRIMARY KEY(later, earlier))")
    # The caretaker only proposes; a judge with no memory confirms (user decision 2026-10-31). Shown only once confirmed.
    columns = {r[1] for r in db.execute('PRAGMA table_info(chapter_overturns)')}
    for name, declaration in (('state', f"TEXT NOT NULL DEFAULT '{CANDIDATE}'"), ('judge', "TEXT NOT NULL DEFAULT ''"),
                              ('reason', "TEXT NOT NULL DEFAULT ''")):
        if name not in columns:
            db.execute(f'ALTER TABLE chapter_overturns ADD COLUMN {name} {declaration}')
    # "Think of this, think of that": the caretaker's judgement, at most RELATED_MAX per chapter, each with its reason
    # (user decision 2026-10-31). Not by likeness alone: that is what tangled the old net into a ball.
    db.execute('CREATE TABLE IF NOT EXISTS chapter_related(later INTEGER NOT NULL, earlier INTEGER NOT NULL, '
               "why TEXT NOT NULL DEFAULT '', PRIMARY KEY(later, earlier))")
    db.execute('CREATE INDEX IF NOT EXISTS chapter_related_earlier ON chapter_related(earlier)')
    # The one-line summary the opening shows (80-100 characters, the online writer's; user decision 2026-10-31).
    if 'line' not in {r[1] for r in db.execute('PRAGMA table_info(chapters)')}:
        db.execute("ALTER TABLE chapters ADD COLUMN line TEXT NOT NULL DEFAULT ''")
    # What went wrong in the chapter, why, how it was solved, and where in the words (user 2026-11-10: the 注意事项 that
    # were piling up in the instructions belong to what happened, found again when the chapter is).
    if 'cautions' not in {r[1] for r in db.execute('PRAGMA table_info(chapters)')}:
        db.execute("ALTER TABLE chapters ADD COLUMN cautions TEXT NOT NULL DEFAULT '[]'")
    # One page each, written by herself, about herself (user decision 2026-10-31); hers alone.
    db.execute("CREATE TABLE IF NOT EXISTS identity_pages(member TEXT PRIMARY KEY, text TEXT NOT NULL, updated TEXT NOT NULL)")
    # Her own notes and the standing agreements, in tables of their own (user 2026-10-31: "以前的那个卡片这个功能完全
    # 删除，不留任何卡片在系统里").
    db.execute('CREATE TABLE IF NOT EXISTS self_notes(id INTEGER PRIMARY KEY, member TEXT NOT NULL, title TEXT NOT NULL, '
               "body TEXT NOT NULL, source INTEGER, created TEXT NOT NULL, delivered INTEGER NOT NULL DEFAULT -1)")
    db.execute('CREATE INDEX IF NOT EXISTS self_notes_member ON self_notes(member, id)')
    db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS self_notes_index USING fts5(words, content='', contentless_delete=1)")
    db.execute('CREATE TABLE IF NOT EXISTS standing(id INTEGER PRIMARY KEY, text TEXT NOT NULL, created TEXT NOT NULL, '
               'updated TEXT NOT NULL)')
    retire_cards(db)


# The memory layer's tables go into a container as it opens: the record layer keeps only the originals, so this layer
# puts them in itself (net.on_open, C1 2026-11-10). Registered here, at import, so opening a container behaves as before.
on_open(ensure)
on_record(lambda net, original, _speaker, lane: begun.begin(net, original, lane, RECENT_SLOTS, PRIVATE, days, overturned_by))


def catch_up():
    """The containers that were opened before this layer was imported: their tables are made now, as this layer arrives
    (C1, 2026-11-10). One place for every container, not one check at every door; containers opened from now on get
    theirs as they open (on_open). Called once, at the end of this module."""
    for net in containers_open():
        if net.closed:  # its owner closed it already: nothing to fill in
            continue
        with net.lock:
            ensure(net.db)


# The old card net and everything made for it (today's check, the judge, coaching, drafts, slips, baseline trials,
# night letters). Their tables go once their two keepers are copied out; an upgrade backup is taken before a new
# version first opens a container (backup.on_start).
CARD_TABLES = ('nodes', 'edges', 'node_index', 'light', 'source_nodes', 'node_vectors', 'own_revisions', 'own_drafts',
               'repeats', 'outer_links', 'reviews', 'arbitrations', 'baseline_runs', 'baseline_calls', 'chapter_drafts',
               'care_pending')


def retire_cards(db):
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if 'nodes' in tables:
        columns = {r[1] for r in db.execute('PRAGMA table_info(nodes)')}
        if 'self_author' in columns:  # her own notes, as she wrote them (the caretaker's drafts for her are not hers)
            for row in db.execute("SELECT id, members, title, body, sources FROM nodes WHERE kind='self' AND self_author='member' "
                                  "AND status IN ('active','candidate') ORDER BY id").fetchall():
                source = (json.loads(row[4] or '[]') or [None])[0]
                note = db.execute('INSERT INTO self_notes(member, title, body, source, created) VALUES(?,?,?,?,?)',
                                  (row[1], row[2], row[3], source, _now())).lastrowid
                db.execute('INSERT INTO self_notes_index(rowid, words) VALUES(?,?)', (note, index_text(row[2] + ' ' + row[3])))
        for row in db.execute("SELECT title, body FROM nodes WHERE pinned=1 AND status IN ('active','candidate') "
                              "AND ','||scenes||',' LIKE '%,always,%' ORDER BY id").fetchall():
            db.execute('INSERT INTO standing(text, created, updated) VALUES(?,?,?)',
                       (row[0] + ('：' + row[1] if row[1] else ''), _now(), _now()))
    for (trigger,) in db.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall():
        db.execute(f'DROP TRIGGER IF EXISTS "{trigger}"')
    for table in CARD_TABLES:
        if table in tables:
            db.execute(f'DROP TABLE IF EXISTS "{table}"')
    if 'deliveries' in tables:
        db.execute("DELETE FROM deliveries WHERE kind!='board'")  # who was sent which card


# Who sees what (user decisions 2026-10-31):
# - a member's private thinking in a joint round (session PRIVATE) is hers alone; the agreed answer (session JOINT)
#   is public and marked as a summary;
# - a hidden round is shown to no member.
PRIVATE, JOINT, DECISION = 'draft', 'joint', 'decision'
HOME_INPUT = 'home'  # homenet.py: the member of the original that opens a home round (what she was given on waking)


def visible_rows(net, rows, reader=None):
    """Of originals rows (id, speaker, member, session; any order), those `reader` may be shown. reader None: what every
    member may see (no one's private thinking). Rounds are worked out here, from the user messages."""
    rows = list(rows)
    if not rows:
        return []
    shut = hidden(net)
    rounds = rounds_of(net, (r['id'] for r in rows))
    out = []
    for r in rows:
        if rounds[r['id']] in shut:
            continue
        if r['session'] == PRIVATE and r['member'] != reader:
            continue
        out.append(r)
    return out


def speaker(row, label, reader=None):
    """How a line is headed: the agreed answer of a joint round says it is a summary; her own private thinking says so."""
    if row['speaker'] == 'user':  # in a home net a round opens with what reached her, not with the user (homenet.py)
        return '眼前' if row['member'] == HOME_INPUT else '用户'
    # Her own lines say "我" in what she reads (user decision 2026-10-31); everyone else stays by name.
    who = '我' if reader and row['member'] == reader else label(row['member'])
    if row['session'] in (JOINT, DECISION):
        return who + ('（决定卡）' if row['session'] == DECISION else '（汇总大家的想法）')
    if row['session'] == PRIVATE:
        return who + '（私下想法，只有本人看得到）'
    return who


def _now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds')


def _when(created):
    try:
        return datetime.datetime.fromisoformat(created)
    except (TypeError, ValueError):
        return None


# ----- rounds (where one begins and ends: lanes.py) ------------------------------------------------------
def round_text(net, rnd, label, limit=None, reader=None, *, format_original=None, originals=None):
    """The round by speaker; private thinking is reader's only (None: nobody's). Hidden rounds have no text."""
    lines = []
    for row in visible_rows(net, round_originals(net, rnd) if originals is None else originals, reader):
        text = net.care_original_text(row['id'])
        if text is None:
            continue
        lines.append(f'{speaker(row, label, reader)}（原话 #{row["id"]}）：' + (format_original(row['id'], text) if format_original else text))
    text = '\n'.join(lines)
    return text[:limit] if limit else text


# ----- building (the caretaker's thread) -----------------------------------------------------------------
class Builder:
    """Places finished rounds into chapters and writes bookmarks; the caretaker runs it in the background."""

    rules = property(lambda self: daily.rules_for(self.net, GAP_SECONDS, MAX_ROUNDS, CHAPTER_CHARS, SAME_TOPIC, BOOKMARK_PROMPT))

    def __init__(self, net, models, vectors, label=None):
        self.net, self.models, self.vectors = net, models, vectors
        self.label = label or (lambda m: net.labels.get(m, m))
        self.centroids = {}  # chapter -> (sum vector, count) for the open chapter's meaning
        self.previous = {}  # lane -> (its chapter's last round, the vector the next round there is compared with, real talk)
        # The bookmark writer: an online model with no memory (the group chat sets it): callable(prompt) -> (reply, its
        # name). Without one (tests, a bare container) the local model writes, as before.
        self.online = None
        self.online_paused_until = 0.0
        # A chapter whose bookmark failed waits on its own, longer each time; the others go on (found 2026-10-31: one
        # failure paused all writing for a minute, and the same chapter was always tried first again). Only the
        # chapter's own failure counts: the writers being paused, busy or offline is not the chapter failing.
        self.failures = {}  # chapter -> (times, not before)
        import threading
        self.cancel = threading.Event()  # set when the caretaker stops: a call in progress is given up
        self.writing = threading.Lock()  # one bookmark at a time, whichever thread asks

    def failed(self, chapter):
        import time as clock
        times = self.failures.get(chapter, (0, 0))[0] + 1
        self.failures[chapter] = (times, clock.monotonic() + min(3600, 30 * 2 ** times))

    def paused(self):
        import time as clock
        return bool(self.online) and clock.monotonic() < self.online_paused_until

    def _rounds(self, chapter):
        with self.net.lock:
            return [r[0] for r in self.net.db.execute('SELECT round FROM chapter_rounds WHERE chapter=? ORDER BY round', (chapter,))]

    ONLINE_CHARS = 60000      # an online model reads a whole chapter; past this, only its beginning and end
    ONLINE_CANDIDATES = 10    # earlier chapters it is shown for "推翻"/"相关"

    def place_pending(self, limit=40):
        """Place up to `limit` finished rounds; returns how many were placed."""
        items = daily.pending(self.net, limit) if self.rules.day is not None else finished_rounds(self.net)[:limit]
        return sum(self.place(rnd) is not None for rnd in items)

    def _latest(self, lane=''):
        """The newest chapter in a lane: a chapter belongs to the lane of its first round, and only grows there."""
        with self.net.lock:
            return self.net.db.execute('SELECT c.* FROM chapters c JOIN originals o ON o.id=c.first_round WHERE o.lane=? '
                                       'ORDER BY c.id DESC LIMIT 1', (lane,)).fetchone()

    def _created(self, original):
        with self.net.lock:
            row = self.net.db.execute('SELECT created FROM originals WHERE id=?', (original,)).fetchone()
        return _when(row[0]) if row else None

    def place(self, rnd):
        rules = self.rules
        if rules.day is not None:
            return daily.place(self.net, rnd, rules)
        with self.net.lock:
            if self.net.db.execute('SELECT 1 FROM chapter_rounds WHERE round=?', (rnd,)).fetchone():
                return None
        text = round_text(self.net, rnd, self.label, ROUND_CHARS)
        vec = self.models.embed([text or ' '])[0]
        lane = lane_of(self.net, rnd)
        current = self._latest(lane)
        full = gap = turned = False
        if current is not None:
            full = current['rounds'] >= rules.rounds or self._chars(current) >= rules.chars
            then, now = self._created(current['last_round']), self._created(rnd)
            gap = bool(then and now and (now - then).total_seconds() > rules.gap)
        short = self._words(rnd) < SHORT_ROUND
        before, talk = None, False
        if current is not None and not gap:  # compared with the round just before (calibrated 2026-10-31)
            before, talk = self._before(current, lane)
            turned = not short and float(before @ vec) < rules.topic
        new = current is None or full or gap or turned
        # a short round that stayed keeps the chapter's real talk in front, so the next round is compared with it;
        # with no real talk yet, the newest short round stands, as _before finds it after a restart
        keep = short and not new and talk
        self.previous[lane] = (rnd, before if keep else vec, keep or not short)
        if new:
            # Too long but still the same matter: the next part of it, with a bookmark of its own (user, 2026-10-31:
            # "书签1对上半部分，书签2对下半部分"), not a new matter.
            chapter = self._open(rnd, current, 'part' if full and not gap and not turned else 'continues')
        else:
            chapter = current['id']
            with self.net.lock:
                self.net.db.execute('UPDATE chapters SET last_round=?, rounds=rounds+1, updated=? WHERE id=?',
                                    (rnd, _now(), chapter))
        with self.net.lock:
            self.net.db.execute('INSERT OR IGNORE INTO chapter_rounds VALUES(?,?)', (chapter, rnd))
        self._add_to_centre(chapter, vec)
        if new and current is not None:
            self._same_matter(chapter, current['id'])
        return chapter

    def _before(self, current, lane):
        """What the next round in `current` is compared with: its newest round with real words. Kept per lane while
        running; after a restart it is found again in the chapter itself, never across the chapter's start (found by
        GPT 2026-11-19: the cache alone fell back to "可以 开始吧" after reopening). With only short rounds, the newest
        of them, running or reopened alike (GPT 2026-11-19). Returns (vector, whether it is real talk)."""
        cached = self.previous.get(lane)
        if cached and cached[0] == current['last_round']:
            return cached[1], cached[2]
        rounds = self._rounds(current['id'])
        talk = next((r for r in reversed(rounds) if self._words(r) >= SHORT_ROUND), None)
        found = current['last_round'] if talk is None else talk
        return self.models.embed([round_text(self.net, found, self.label, ROUND_CHARS) or ' '])[0], talk is not None

    def _words(self, rnd):
        """How many characters a round's visible words run to, without spaces or speaker names."""
        rows = visible_rows(self.net, round_originals(self.net, rnd))
        return sum(len(re.sub(r'\s', '', self.net.care_original_text(r['id']) or '')) for r in rows)

    def _chars(self, chapter):
        """How many characters the chapter's words already run to (what a member reads when it is the current one)."""
        rows = visible_rows(self.net, span_originals(self.net, chapter['first_round'], chapter['last_round']))
        return sum(len(self.net.care_original_text(r['id']) or '') for r in rows)

    def _open(self, rnd, before, kind='continues'):
        with self.net.lock:
            chapter = self.net.db.execute(
                'INSERT INTO chapters(first_round, last_round, rounds, created, updated) VALUES(?,?,1,?,?)',
                (rnd, rnd, _now(), _now())).lastrowid
            if before is not None:
                self.net.db.execute('INSERT OR IGNORE INTO chapter_links VALUES(?,?,?)', (before['id'], chapter, kind))
        return chapter

    def _centre(self, chapter):
        if chapter in self.centroids:
            total, count = self.centroids[chapter]
            return total / max(1e-9, float((total @ total) ** 0.5))
        if self.vectors.has(chapter):
            return self.vectors.matrix[self.vectors.pos[chapter]]
        return None

    def _add_to_centre(self, chapter, vec):
        total, count = self.centroids.get(chapter, (None, 0))
        if total is None and self.vectors.has(chapter):
            total, count = self.vectors.matrix[self.vectors.pos[chapter]].copy(), 1
        total = vec.copy() if total is None else total + vec
        self.centroids = {chapter: (total, count + 1)}  # only the open chapter is kept in memory
        self.vectors.put(chapter, total / max(1e-9, float((total @ total) ** 0.5)))

    def _same_matter(self, chapter, previous):
        """When a chapter has its first round: an older chapter on the same matter gets a road."""
        centre = self._centre(chapter)
        if centre is None:
            return
        for other, score in self.vectors.search(centre, k=3, exclude=[chapter, previous]):
            if score >= SAME_MATTER:
                with self.net.lock:
                    self.net.db.execute("INSERT OR IGNORE INTO chapter_links VALUES(?,?,'same')", (other, chapter))
                break

    def stale(self, limit=5):
        """Chapters whose bookmark is missing or older than their rounds; the open one waits until it has grown."""
        import time as clock
        now = clock.monotonic()
        with self.net.lock:
            if self.rules.day is not None:
                rows = daily.stale(self.net, limit + len(self.failures))
            else:
                newest = self.net.db.execute('SELECT max(id) FROM chapters').fetchone()[0]
                rows = [r[0] for r in self.net.db.execute(
                    'SELECT id FROM chapters WHERE written<rounds AND (id<? OR rounds-written>=3) ORDER BY id DESC LIMIT ?',
                    (newest or 0, limit + len(self.failures)))]
        # one that failed waits on its own; one that failed GIVE_UP times is left until it changes (reopen())
        return [c for c in rows if self.failures.get(c, (0, 0))[1] <= now and self.failures.get(c, (0, 0))[0] < GIVE_UP][:limit]

    def reopen(self, original):
        """A reply came in for a round already in a written chapter (a member answered late, e.g. after a long change
        round): its bookmark is written again, so the late words are not left out."""
        with self.net.lock:
            rnd = original if self.rules.day is not None else round_of(self.net, original)
            row = self.net.db.execute('SELECT c.id, c.rounds, c.written FROM chapter_rounds r JOIN chapters c ON c.id=r.chapter '
                                      'WHERE r.round=?', (rnd,)).fetchone()
            if row and row['written'] and row['written'] >= row['rounds']:
                self.net.db.execute('UPDATE chapters SET written=? WHERE id=?', (row['rounds'] - 1, row['id']))
                self.failures.pop(row['id'], None)
                return row['id']
        return None

    def compact(self, rounds, originals=None):
        """The chapter as the bookmark writer reads it, within what a small local model can take at once: the user's
        words in full (they say what the matter is and what was decided), each reply's beginning (what it is about)
        and end (where it came out). Measured 2026-10-31: whole chapters of the work chat ran to 18,000 characters and
        never fitted, so no bookmark was ever written there."""
        def cut(text, head, tail):
            return text if len(text) <= head + tail + 10 else text[:head] + ' …… ' + text[-tail:]
        lines = []
        if originals is None:
            originals = (row for rnd in rounds for row in round_originals(self.net, rnd))
        for row in visible_rows(self.net, originals):
            said = self.net.care_original_text(row['id']) or ''
            if row['session'] != DECISION:
                said = cut(said, 500, 100) if row['speaker'] == 'user' else cut(said, 280, 140)
            lines.append(f'{speaker(row, self.label)}（原话 #{row["id"]}）：{said}')
        text = '\n'.join(lines)
        if len(text) > BOOKMARK_CHARS:  # still too long: the beginning says what it was about, the end how it ended
            text = text[:BOOKMARK_CHARS // 2] + '\n……（中间省略）……\n' + text[-BOOKMARK_CHARS // 2:]
        return text

    def related(self, chapter, limit=6):
        """Earlier chapters with a bookmark that this one might change: the one before it, those marked the same
        matter, and the closest in meaning. (id, title, outcome)."""
        with self.net.lock:
            picks = [r[0] for r in self.net.db.execute(
                "SELECT src FROM chapter_links WHERE dst=? AND kind IN ('part','continues','same') AND src<? "
                "ORDER BY kind='part' DESC", (chapter, chapter))]
        centre = self._centre(chapter)
        if centre is not None:
            picks += [c for c, _ in self.vectors.search(centre, k=limit + 2, exclude=[chapter]) if c < chapter]
        out = []
        for c in dict.fromkeys(picks):
            with self.net.lock:
                row = self.net.db.execute("SELECT id, title, outcome FROM chapters WHERE id=? AND title!=''", (c,)).fetchone()
            if row:
                out.append((row[0], row[1], row[2]))
            if len(out) >= limit:
                break
        return out

    @staticmethod
    def _earlier(related):
        return '\n'.join(f'第 {c} 章 · {t} · 结果：{o or "未定"}' for c, t, o in related) or '（没有）'

    def write(self, chapter):
        """One bookmark from the chapter's own words, by the online writer: the whole chapter (up to ONLINE_CHARS),
        ten earlier chapters to judge overturns against, one fresh request with no memory. Without an online writer
        (tests, a bare container) the local model writes from an outline.
        -> True written; False the chapter's own failure (unusable answer); None not now (paused, busy, offline)."""
        with self.writing:
            return self._write(chapter)

    def _write(self, chapter):
        import time as clock
        with self.net.lock:
            row = self.net.db.execute('SELECT * FROM chapters WHERE id=?', (chapter,)).fetchone()
            rounds = [r[0] for r in self.net.db.execute('SELECT round FROM chapter_rounds WHERE chapter=? ORDER BY round',
                                                        (chapter,))]
            calendar, multiple = daily.metadata_for_bookmark(self.net.db, chapter)
            originals = daily.rows(self.net.db, chapter) if calendar else None
        if not row:
            return False
        template = (self.rules.bookmark if self.rules.day is not None else daily.LIFE_BOOKMARK_PROMPT) if calendar else BOOKMARK_PROMPT
        if self.paused():
            return None
        value, writer = None, ''
        if self.online:
            text = (round_text(self.net, None, self.label, originals=originals) if calendar else
                    '\n'.join(t for t in (round_text(self.net, r, self.label) for r in rounds) if t))
            if len(text) > self.ONLINE_CHARS:
                text = text[:self.ONLINE_CHARS // 2] + '\n……（中间省略）……\n' + text[-self.ONLINE_CHARS // 2:]
            related = self.related(chapter, limit=self.ONLINE_CANDIDATES)
            try:
                raw, writer = self.online(template.format(text=text, earlier=self._earlier(related), **calendar), self.cancel)
            except NoWriter:  # nobody connected at all: the local model, below
                writer = None
            except Busy:  # everyone who could write is answering the user: soon again
                self.online_paused_until = clock.monotonic() + BUSY_WAIT
                return None
            except Exception:  # offline, no key, out of quota, timed out: every chapter waits a while, then tried again
                self.online_paused_until = clock.monotonic() + OFFLINE_WAIT
                return None
            if writer is not None:
                start, end = (raw or '').find('{'), (raw or '').rfind('}')
                try:
                    value = json.loads(raw[start:end + 1]) if start >= 0 and end > start else None
                except ValueError:
                    value = None
        if not self.online or writer is None:
            writer = ''
            related = self.related(chapter)
            value = self.models.chat_json(template.format(text=self.compact(rounds, originals), earlier=self._earlier(related), **calendar),
                                          max_tokens=800)  # (+200 for 注意事项)
        if not isinstance(value, dict):  # no JSON came back: tried again later, never guessed
            return False
        title = str(value.get('标题', '') or '').strip()[:40]
        covers = value.get('讲了') or []
        covers = [covers] if isinstance(covers, str) else covers  # one sentence, not a list: kept whole, never split
        covers = [str(c).strip()[:160] for c in covers if str(c).strip()][:16]
        outcome = str(value.get('结果', '') or '').strip()[:400]
        summary = compact_summary(str(value.get('一句话', '') or ''), 2 * (LINE_CHARS[1] + 40))
        if not title:
            return False
        fields = {}
        if calendar:
            title, fields, summary = daily.verified_bookmark(self.net, value, calendar, multiple, visible_rows(self.net, originals), title, summary, covers)
            outcome = ''
        offered = {c for c, _, _ in related}

        def judged(key, reason):  # only chapters it was shown; anything else is a guess and is dropped
            out = []
            for item in value.get(key) or []:
                try:
                    earlier_id = int(str(item.get('章', '')).strip().lstrip('第').rstrip('章').strip())
                except (AttributeError, ValueError):
                    continue
                if earlier_id in offered and earlier_id not in [e for _, e, _ in out]:
                    out.append((chapter, earlier_id, str(item.get(reason, '') or '').strip()[:120]))
            return out
        overturns = judged('推翻', '改了什么')
        linked = [r for r in judged('相关', '为什么') if r[1] not in {e for _, e, _ in overturns}][:RELATED_MAX]
        cautions = [] if calendar else self._cautions(value.get('注意事项'), rounds)
        # The online writer's overturns stand as written, signed with its name (no judge since the comparison); the
        # local model's stay proposals, never shown.
        state = CONFIRMED if writer else CANDIDATE
        with self.net.lock:
            self.net.db.execute('DELETE FROM chapter_overturns WHERE later=?', (chapter,))  # a rewrite judges afresh
            self.net.db.executemany('INSERT OR IGNORE INTO chapter_overturns(later, earlier, what, state, judge) VALUES(?,?,?,?,?)',
                                    [(a, b, w, state, writer) for a, b, w in overturns])
            self.net.db.execute('DELETE FROM chapter_related WHERE later=?', (chapter,))
            self.net.db.executemany('INSERT OR REPLACE INTO chapter_related VALUES(?,?,?)', linked)
            self.net.db.execute('UPDATE chapters SET title=?, covers=?, outcome=?, line=?, cautions=?, written=?, updated=? '
                                'WHERE id=?', (title, json.dumps(covers, ensure_ascii=False), outcome, summary,
                                               json.dumps(cautions, ensure_ascii=False), row['rounds'], _now(), chapter))
            self.net.db.execute('DELETE FROM chapter_index WHERE rowid=?', (chapter,))
            field_json = daily.save_details(self.net.db, chapter, fields) if calendar else ''
            said = ' '.join(daily.sections(field_json) if calendar else (f'{c["错"]} {c["原因"]} {c["解决"]}' for c in cautions))
            self.net.db.execute('INSERT INTO chapter_index(rowid, words) VALUES(?,?)',
                                (chapter, index_text(title + ' ' + ' '.join(covers) + ' ' + outcome + ' ' + summary + ' ' + said)))
        return True

    CAUTIONS_MAX = 3

    def _cautions(self, given, rounds):
        """注意事项 as written, at most CAUTIONS_MAX; an original number not in this chapter's words is dropped (never
        pointed at words that are not there); a cause or a fix left out is said plainly, never filled in."""
        if not isinstance(given, list):
            return []
        with self.net.lock:
            ids = {row['id'] for rnd in rounds for row in round_originals(self.net, rnd)}
        out = []
        for item in given:
            if not isinstance(item, dict):
                continue
            wrong = ' '.join(str(item.get('错', '') or '').split())[:160]
            if not wrong:
                continue
            refs = item.get('原话') or []
            refs = refs if isinstance(refs, list) else [refs]
            found = []
            for r in refs:
                try:
                    r = int(str(r).strip().lstrip('#'))
                except ValueError:
                    continue
                if r in ids and r not in found:
                    found.append(r)
            out.append({'错': wrong,
                        '原因': ' '.join(str(item.get('原因', '') or '').split())[:160] or '原因未查清',
                        '解决': ' '.join(str(item.get('解决', '') or '').split())[:160] or '还没解决',
                        '原话': found[:6]})
            if len(out) >= self.CAUTIONS_MAX:
                break
        return out


def index_originals(net, batch=500):
    """Index the next originals not yet in the words index; returns how many (background, no model needed)."""
    with net.lock:
        upto = int(net._meta('original_index_upto') or 0)
        rows = net.db.execute('SELECT id FROM originals WHERE id>? ORDER BY id LIMIT ?', (upto, batch)).fetchall()
    for (i,) in rows:
        with net.lock:
            text = net.care_original_text(i) or ''
            net.db.execute('DELETE FROM original_index WHERE rowid=?', (i,))
            net.db.execute('INSERT INTO original_index(rowid, words) VALUES(?,?)', (i, index_text(text)))
            net._set_meta('original_index_upto', str(i))
    return len(rows)


def _snippet(text, query, width=70):
    """A piece of the line around the first word of the query found in it."""
    match = literal_pattern(query).search(text) if query.strip() else None
    at = match.start() if match else next((text.lower().find(t) for t in tokens(query) if len(t) > 1 and t in text.lower()), 0)
    start = max(0, at - width // 3)
    return ('…' if start else '') + text[start:start + width].replace('\n', ' ') + ('…' if start + width < len(text) else '')


def original_search_hits(net, query, reader, k, *, meanings=()):
    return [row for _, row in original_ranked_hits(net, query, reader, meanings=meanings)]


def original_ranked_hits(net, query, reader, *, meanings=()):
    """Ranked, visible originals with their chapter."""
    number = query.strip().lstrip('#')
    direct = [int(number)] if re.fullmatch(r'[0-9]{1,18}', number) else []
    with net.lock:
        words = keyword_hits(net.db, 'original_index', count_variants(query), 40)
        found = list(dict.fromkeys((*direct, *words, *meanings)))
        rows = net.db.execute(
            'SELECT id, speaker, member, session, lane, coalesce((SELECT d.chapter FROM chapter_rounds r JOIN life_chapter_days d '
            'ON d.chapter=r.chapter WHERE r.round=hit.id), (SELECT max(chapter) FROM chapter_rounds WHERE round=coalesce('
            "(SELECT max(id) FROM originals WHERE speaker='user' AND lane=hit.lane AND id<=hit.id), 0) "
            'AND chapter NOT IN (SELECT chapter FROM life_chapter_days))) AS chapter '
            f"FROM originals AS hit WHERE id IN ({','.join('?' * len(found))})", found).fetchall() if found else []
    allowed = {r['id']: r for r in visible_rows(net, rows, reader)}
    pattern = literal_pattern(query)
    exact = [i for i in words if i in allowed and pattern.search(net.care_original_text(i) or '')]
    return [(priority, allowed[i]) for i, priority in rank_hits(words, meanings, direct + exact).items() if i in allowed]


def original_search_preview(net, row, query, label, reader):
    i, chapter = row['id'], row['chapter']
    where = (f'第 {chapter} 章' if chapter else '还没分章') + lanes_where(row['lane'], net)
    return f'{where} · 原话 #{i}（{speaker(row, label, reader)}）：{_snippet(net.care_original_text(i) or "", query)}'


def search_originals(net, query, label, reader=None, k=5):
    return [original_search_preview(net, row, query, label, reader) for row in original_search_hits(net, query, reader, k)[:k]]


# ----- reading (the reply path: index lookups only, no model call) -----------------------------------------
def search(net, query, k=6, *, meanings=(), visible=False):
    return list(search_hits(net, query, k, meanings=meanings, visible=visible))


def search_hits(net, query, k, *, meanings=(), visible=False):
    with net.lock:
        return chapter_hits(net.db, query, k, meanings=meanings, visible=visible)


def chapter_of_round(net, rnd):
    with net.lock:
        row = net.db.execute('SELECT chapter FROM chapter_rounds WHERE round=? ORDER BY chapter DESC LIMIT 1', (rnd,)).fetchone()
    return row[0] if row else None


def overturned_by(net, chapter):
    """Later chapters whose bookmark says they changed this chapter's conclusion (the online writer's overturns;
    until 2026-10-31 this came from the card net's roads, which are gone)."""
    with net.lock:
        return [r[0] for r in net.db.execute('SELECT later FROM chapter_overturns WHERE earlier=? AND state=? ORDER BY later',
                                             (chapter, CONFIRMED))]


def participation(net, chapter, label, reader=None):
    """Who spoke in the chapter and how much, counted from the record: names, and "我" for the one reading it
    (user decision 2026-10-31; the rest of a bookmark is written by the caretaker and keeps names)."""
    with net.lock:
        chapter_range = net.db.execute('SELECT first_round, last_round FROM chapters WHERE id=?', (chapter,)).fetchone()
        rows = (daily.rows(net.db, chapter) if daily.details(net.db, chapter) else
                span_originals(net, *chapter_range) if chapter_range else ())
    counts, where = {}, {}
    for row in visible_rows(net, rows):  # public lines only
        who = 'user' if row['speaker'] == 'user' else row['member']
        counts[who] = counts.get(who, 0) + 1
        where.setdefault(who, []).append(row['id'])
    parts = []
    if 'user' in counts:
        parts.append(f'用户 {counts.pop("user")} 段')
    for who, n in counts.items():
        ids = where[who]
        shown = '、'.join(f'#{i}' for i in ids[:4]) + ('…' if len(ids) > 4 else '')
        parts.append(f'{"我" if reader and who == reader else label(who)} {n} 段（{shown}）')
    return '；'.join(parts)


def own_words(net, member, label=None):
    """The names that mean her: what the group calls her now, the user's names and nicknames for her (set by the group
    chat as net.reader_names), her id. Longest first, so a longer name is taken before a shorter one inside it."""
    words = {member, getattr(net, 'labels', {}).get(member, '')}
    if label:
        words.add(label(member))
    words.update(getattr(net, 'reader_names', {}).get(member, ()))
    return sorted((w for w in words if w and len(w) >= 2), key=len, reverse=True)


_HAS_CJK = re.compile(r'[\u4e00-\u9fff]')


def as_mine(text, words):
    """Her own name -> 我, in a text written about everyone (user's design 2026-10-31: a bookmark keeps the names; given
    to Claude, "Claude 也投了团子" reads "我也投了团子"). Stored and searched as written; only what she reads changes.
    - whole names only: GPT inside ChatGPT stays, and so does a name that is part of a product or model name
      ("Claude Code", "GPT-5", "DeepSeek API");
    - the spaces Chinese puts around a Latin name go with it ("交给 Claude 改" -> "交给我改");
    - Chinese text only for now: English needs "I"/"me"/"my" by grammar, so an English bookmark keeps the name."""
    if not text or not words or not _HAS_CJK.search(text):
        return text
    names = '|'.join(re.escape(w) for w in words)
    pattern = re.compile(r'(?<![A-Za-z0-9_])(?<![A-Za-z0-9_] )(?:' + names + r')(?![A-Za-z0-9_])(?!-?\d)(?!\.\d)(?! ?[A-Za-z])', re.I)
    text = pattern.sub('\x1e', text)
    text = re.sub(r'(?<=[^\sA-Za-z0-9]) \x1e', '\x1e', text)
    text = re.sub(r'\x1e (?=[^\sA-Za-z0-9])', '\x1e', text)
    return text.replace('\x1e', '我')


def bookmark(net, chapter, label, roads=True, reader=None):
    """The bookmark as a member reads it (reader: her own name in it says "我")."""
    with net.lock:
        row = net.db.execute('SELECT * FROM chapters WHERE id=?', (chapter,)).fetchone()
        created = net.db.execute('SELECT min(created), max(created) FROM originals WHERE id IN '
                                 '(SELECT round FROM chapter_rounds WHERE chapter=?)', (chapter,)).fetchone()
        calendar = daily.details(net.db, chapter)
    if not row:
        return ''
    start, end = _when(created[0]), _when(created[1])
    when = ''
    if start:
        local = start.astimezone()
        when = local.strftime('%m-%d %H:%M') + ('' if not end or end == start else '–' + end.astimezone().strftime('%H:%M'))
    title = row['title'] or '（书签还没写好）'
    lines = [f'第 {chapter} 章 · {when} · {title}']
    covers = json.loads(row['covers'] or '[]')
    if covers:
        lines.append('讲了：' + '；'.join(covers))
    if row['outcome']:
        lines.append('结果：' + row['outcome'])
    with net.lock:  # what the bookmark writer judged changed (CONFIRMED); the local model's proposals are never shown
        judged_later = net.db.execute('SELECT later, what FROM chapter_overturns WHERE earlier=? AND state=? ORDER BY later',
                                      (chapter, CONFIRMED)).fetchall()
        judged_earlier = net.db.execute('SELECT earlier, what FROM chapter_overturns WHERE later=? AND state=? ORDER BY earlier',
                                        (chapter, CONFIRMED)).fetchall()
    for other, what in judged_later:
        lines.append(f'这章的结论被第 {other} 章改了（{what}）')
    for other, what in judged_earlier:
        lines.append(f'这章改了第 {other} 章的结论（{what}）')
    if row['line']:
        lines.insert(1, '一句话：' + row['line'])
    with net.lock:  # a part of a longer matter says so, and where the part before it is
        before = net.db.execute("SELECT src FROM chapter_links WHERE dst=? AND kind='part'", (chapter,)).fetchone()
        after = net.db.execute("SELECT dst FROM chapter_links WHERE src=? AND kind='part'", (chapter,)).fetchone()
    if before or after:
        lines.insert(1, '（同一件事分成了几段：' + '；'.join(([f'前一段是第 {before[0]} 章'] if before else []) +
                                                     ([f'后一段是第 {after[0]} 章'] if after else [])) + '）')
    later = overturned_by(net, chapter)
    if later:
        lines.append('后来改了，见第 ' + '、'.join(str(c) for c in later) + ' 章')
    lines.append('参与：' + participation(net, chapter, label, reader))
    if roads:
        with net.lock:
            links = net.db.execute('SELECT src, dst, kind FROM chapter_links WHERE src=? OR dst=?', (chapter, chapter)).fetchall()
        named = [f"{ROAD_NAMES[k]}第 {d if s == chapter else s} 章" for s, d, k in links if k not in ('continues', 'part')]
        if named:
            lines.append('相关：' + '；'.join(named))
        thought = [f'第 {c} 章（{why}）' if why else f'第 {c} 章' for c, why in related_roads(net, chapter)]
        if thought:  # the writer's judgement of what else it touches, each with its reason
            lines.append('可能相关：' + '；'.join(thought))
    lines.extend(daily.sections(calendar['details']) if calendar else ())
    cautions = json.loads(row['cautions'] or '[]') if 'cautions' in row.keys() else []
    if cautions:  # under 相关 (user 2026-11-10): what went wrong, why, how it was solved, and where in the words
        lines.append('注意事项：')
        for c in cautions:
            refs = '、'.join(f'#{r}' for r in c.get('原话') or [])
            lines.append(f'- {c["错"]}；原因：{c["原因"]}；解决：{c["解决"]}' + (f'（原话 {refs}）' if refs else ''))
    text = '\n'.join(lines)
    return as_mine(text, own_words(net, reader, label)) if reader else text


def related_roads(net, chapter):
    """(other chapter, why) the caretaker judged related, either way round."""
    with net.lock:
        return [(r[0], r[1]) for r in net.db.execute(
            'SELECT earlier, why FROM chapter_related WHERE later=? UNION ALL SELECT later, why FROM chapter_related WHERE earlier=?',
            (chapter, chapter))]


def neighbours(net, chapter, limit=ROAD_SLOTS):
    """Chapters one step along the roads: the other parts of the same matter first, then the caretaker's "related"
    and the judge's "changed" (they carry a reason), then "same matter". (chapter, why)"""
    with net.lock:
        out = [(r[0], '同一件事的另一段') for r in net.db.execute(
            "SELECT CASE WHEN src=? THEN dst ELSE src END FROM chapter_links WHERE (src=? OR dst=?) AND kind='part'",
            (chapter, chapter, chapter))]
    out += related_roads(net, chapter)
    with net.lock:
        out += [(r[0], r[1]) for r in net.db.execute(
            f"SELECT earlier, what FROM chapter_overturns WHERE later=? AND state='{CONFIRMED}' UNION ALL "
            f"SELECT later, what FROM chapter_overturns WHERE earlier=? AND state='{CONFIRMED}'", (chapter, chapter))]
        out += [(r[0], '') for r in net.db.execute(
            "SELECT CASE WHEN src=? THEN dst ELSE src END FROM chapter_links WHERE (src=? OR dst=?) AND kind='same'",
            (chapter, chapter, chapter))]
    seen, picked = set(), []
    for c, why in out:
        if c not in seen:
            seen.add(c)
            picked.append((c, why))
    return picked[:limit]


UNWRITTEN = '（书签还没写好）'


def title(net, chapter):
    with net.lock:
        row = net.db.execute('SELECT title FROM chapters WHERE id=?', (chapter,)).fetchone()
    return (row[0] if row else '') or UNWRITTEN


# Version 0.2 (user 2026-10-31: "醒来就记得"): the opening lists the stages one line each, oldest first, with no
# explanation; the whole bookmark comes when she opens the chapter (open_chapters).
INTRO = '之前聊过的：'
# What she has been doing lately comes first, whatever the message says (real-conversation check 2026-10-31: the
# opening held only what the user's words found, so "聊聊你最近怎么样" brought chapters 3, 4 and 5 and nothing of
# the last days; she woke up to search results, not to where she was).
RECENT_INTRO = '最近在聊的：'
RECENT_SLOTS = 4
# Under each of those, one thing she really said there, word for word (2026-10-31). Found that night: she recognized
# herself not in a summary but in her own unedited words ("读到 #169 那条，我能看出那就是我会说的话"), and the members
# trust the record because nothing in it was polished. The bookmark says what happened; this line is her voice.
QUOTE_CHARS = 120


def own_quote(net, chapter, reader, before=None, *, english=False):
    """Her last words in a chapter, verbatim: its first sentence (or the beginning, cut with "……"), never reworded.
    '' when she said nothing there (she was not part of it), or when those words are in the recent chat anyway
    (before: the first original of the recent chat)."""
    with net.lock:
        rows = (daily.rows(net.db, chapter) if daily.details(net.db, chapter) else
                [row for rnd, in net.db.execute('SELECT round FROM chapter_rounds WHERE chapter=? ORDER BY round', (chapter,))
                 for row in round_originals(net, rnd)])
    mine = [row for row in visible_rows(net, rows, reader) if row['speaker'] == 'ai' and row['member'] == reader]
    # what she said to the group first; her private draft only when that is all there is (a draft opens with a note
    # to whoever sums up, "这句话是问 DeepSeek 的，供汇总参考：", which is not her voice)
    mine = [row for row in mine if row['session'] != PRIVATE] or mine
    if not mine:
        return ''
    last = max(mine, key=lambda row: row['id'])
    if before is not None and last['id'] >= before:
        return ''
    text = net.care_original_text(last['id']) or ''
    # the formatting marks (bold, headings, list dashes) are not her words; cut mid-way they read as noise
    plain = re.sub(r'[*#`]+', '', text)
    sentences = [re.sub(r'^[-•>]\s*', '', s.strip()) for s in re.findall(r'[^。！？!?\n]+[。！？!?]?', plain) if s.strip()]
    sentences = [s for s in sentences if s]
    # a lead-in that only announces what follows ("只给汇总提三点：") is passed over for what it announces
    said = next((s for s in sentences if not s.endswith(('：', ':'))), '')
    if not said:
        return ''
    said = said[:QUOTE_CHARS] + ('……' if len(said) > QUOTE_CHARS else '')
    return f'  I said: “{said}”' if english else f'　我当时说：“{said}”'


def days(net, chapter):
    """When a chapter was said, local time, as the board shows it: "（10/31）", "（10/31–11/01）";
    the year joins in when the chapter crosses a year or is not from this year. '' when no time is known."""
    with net.lock:  # the originals' own times, like bookmark(): a bookmark may be written days later
        if shown := daily.display_day(net.db, chapter, datetime.datetime.now().astimezone().year):
            return shown
        created = net.db.execute('SELECT min(created), max(created) FROM originals WHERE id IN '
                                 '(SELECT round FROM chapter_rounds WHERE chapter=?)', (chapter,)).fetchone()
    start, end = (_when(created[0]), _when(created[1])) if created else (None, None)
    if not start:
        return ''
    start, end = start.astimezone(), (end or start).astimezone()
    year = start.year != end.year or start.year != datetime.datetime.now().astimezone().year
    shown = lambda d: (f'{d.year}/' if year else '') + d.strftime('%m/%d')
    return f'（{shown(start)}' + ('' if end.date() == start.date() else '–' + shown(end)) + '）'


def line(net, chapter, reader=None, label=None, *, english=False):
    """One stage in one line: chapter, its days, title, what came of it, and whether a later chapter changed it.
    reader: her own name in it says "我" (as_mine)."""
    with net.lock:
        row = net.db.execute('SELECT title, outcome, line FROM chapters WHERE id=?', (chapter,)).fetchone()
    if not row:
        return ''
    said = row['line'] or row['outcome']  # the writer's one line (80-100 characters); older bookmarks: the outcome
    text = en.chapter_line(chapter, days(net, chapter), row['title'], said, overturned_by(net, chapter), english=english)
    return as_mine(text, own_words(net, reader, label)) if reader and not english else text


def context(net, member, query, label, recent_rounds=(), budget=3000, ceiling=None, lane='', turn=None, trace=None,
            draw_layout=None, *, english=False):
    """This turn's bookmarks for one member: (text, shown chapters, overflow count).
    lane: the side thread she answers in: what was talked about lately, and what is lit, are that lane's."""
    ceiling = max(budget, ceiling or budget)
    turn = net.turn if turn is None else turn
    found = search(net, query)
    if found:
        light(net, found, lane=lane, turn=turn)
    current = [c for c in dict.fromkeys(chapter_of_round(net, r) for r in recent_rounds) if c]
    with net.lock:
        live = begun.live_filter(net, lane, turn, IN_USE_TURNS)
        lit = [r for r in lit_chapters(net, lane) if turn - max(r['lit_turn'], r['used_turn']) <= IN_USE_TURNS
               and live(r['chapter'], r['used_turn'])]
        # the newest with a bookmark: one still without (just begun) is in the recent chat, and is written first
        latest = [r[0] for r in net.db.execute("SELECT c.id FROM chapters c JOIN originals o ON o.id=c.first_round "
                                               "WHERE c.title!='' AND o.lane=? ORDER BY c.id DESC LIMIT ?",
                                               (lane or '', RECENT_SLOTS))][::-1]
    fresh = [r['chapter'] for r in lit if r['lit_turn'] == turn and r['chapter'] not in current and r['chapter'] not in latest]
    in_use = sorted((r for r in lit if r['chapter'] not in fresh and r['chapter'] not in current and r['chapter'] not in latest),
                    key=lambda r: (-max(r['used_turn'], r['lit_turn']), r['chapter']))
    order = fresh[:NEW_SLOTS] + [r['chapter'] for r in in_use][:USED_SLOTS]
    left = max(0, len(fresh) - NEW_SLOTS) + max(0, len(in_use) - USED_SLOTS)
    # The chapter being talked about now: its rounds are partly in the recent chat; its bookmark says how it began.
    order = [c for c in current if c not in order][:1] + order
    recent, used = {}, 0
    with net.lock:
        before = net.db.execute(f"SELECT min(id) FROM originals WHERE id IN ({','.join('?' * len(recent_rounds))})",
                                list(recent_rounds)).fetchone()[0] if recent_rounds else None
    for chapter in latest:  # the last few chapters, oldest first, like the last pages of a diary
        text = line(net, chapter, member, label, english=english) if title(net, chapter) != UNWRITTEN else ''
        quote = own_quote(net, chapter, member, before, english=english) if text and member else ''
        text = text + ('\n' + quote if quote else '')
        if text and used + len(text) <= ceiling:
            text = daily.add_today_notes(net, chapter, text, ceiling - used, member and (lambda s: as_mine(s, own_words(net, member, label))))
            recent[chapter] = text
            used += len(text) + 1
        left += bool(text) and chapter not in recent  # did not fit: counted, not reported as shown (found 11-20)
    lines, shown = {}, [*recent]
    for chapter in dict.fromkeys(c for c in order if c not in latest):
        text = line(net, chapter, member, label, english=english) if title(net, chapter) != UNWRITTEN else ''
        if not text:
            continue
        cap = ceiling if chapter in fresh or chapter in current else budget
        if used + len(text) > cap:
            left += 1
            continue
        lines[chapter] = text
        used += len(text) + 1
        shown.append(chapter)
    main, said, used, missed = begun.shown(net, lane, latest, lines, used, ceiling, RECENT_SLOTS,
        lambda s: as_mine(s, own_words(net, member, label)) if member and not english else s,
        lambda rows: visible_rows(net, rows, member), lambda row: speaker(row, label, member), english=english, layout=draw_layout)
    latest, left, shown = latest + list(main), left + missed, [*main, *shown]  # a side thread's beginning: borrowed last, shown first
    roads, why = [], {}
    for chapter in [c for c in shown if c not in latest]:
        for other, reason in neighbours(net, chapter):
            if other not in shown and other not in roads and other not in latest and live(other) and title(net, other) != UNWRITTEN:
                roads.append(other)
                why[other] = (chapter, reason)
    for chapter in roads[:ROAD_SLOTS]:  # one step along the roads: a line like the others, and why it came along
        via, reason = why[chapter]
        text = line(net, chapter, english=english)
        if english:
            lines[chapter] = text + f' (related to chapter {via}' + (f': {reason}' if reason else '') + ')'
        else:
            text += f'（和第 {via} 章相关' + (f'：{reason}' if reason else '') + '）'
            lines[chapter] = as_mine(text, own_words(net, member, label)) if member else text
    left += max(0, len(roads) - ROAD_SLOTS)
    # What did not fit is never dropped in silence: a fact in the heading, no explanation.
    head = ((f'Earlier conversations ({left} chapters omitted):' if left else 'Earlier conversations:') if english
            else INTRO[:-1] + f'（另有 {left} 章没列出）：' if left else INTRO)
    groups = [(h, g) for h, g in ((begun.INTRO_EN if english else begun.INTRO, main), ('Recent conversations:' if english
                                   else RECENT_INTRO, recent), (head, dict(sorted(lines.items())))) if g]
    parts = [heading + '\n' + '\n'.join(entries.values()) for heading, entries in groups] + ([said] if said else [])  # groups: chapters only
    if draw_layout is not None:
        draw_layout.update(chapter_groups=groups, borrowed_words=said)
    if trace is not None:
        trace.update(found=found, chapters=[*main, *recent, *sorted(lines)])
    return ('\n\n'.join(parts), shown, left) if parts else ('', [], 0)


# ----- her own page: who she is, in her own words (user decision 2026-10-31) -------------------------------
IDENTITY_CHARS = 800  # user 2026-11-10 (was 400); how much she has used is shown beside it


def _identity_tag():
    from .tags import outside_code
    return outside_code(r'<我是谁>\s*(.*?)\s*</我是谁>', re.S)


identity_snapshot = own_store.identity_snapshot


def identity(net, member):
    return own_store.render_identity(net, member, identity_snapshot(net, member)[0])


def take_identity(net, member, text, *, expected=None, on_result=None):
    """She rewrites her page (the last <我是谁> in her reply wins; an empty one clears it). The tag is taken out."""
    tag = _identity_tag()
    found = tag.findall(text or '')
    if not found:
        return text or ''
    if not getattr(net, 'own_life', False):
        revision = own_store.save_identity(net, member, found[-1].strip()[:IDENTITY_CHARS], expected)
        if on_result is not None: on_result(revision)
    return tag.sub('', text).strip()


def identity_block(net, member, snapshot=None, *, english=False):
    page = identity(net, member) if snapshot is None else own_store.render_identity(net, member, snapshot[0])
    if page:
        return own_store.identity_heading(net, page, IDENTITY_CHARS, english=english) + page
    return ''  # how to write it is one line in the tools list (IDENTITY_HOW)


# version 0.2: one line in the tools list; the page itself rides in identity_block
IDENTITY_HOW = (f'[我是谁] <我是谁>整页内容</我是谁>：我自己的那一页，只有我看得到，每轮都在（最多 {IDENTITY_CHARS} 字），'
                '写新的就整页换掉；写不写、写什么由我定。')


# ----- standing agreements and her own notes: their own tables (user 2026-10-31: no cards left in the system) ----
STANDING_CHARS = 2000


def standing(net, member=None, cap=STANDING_CHARS):
    """The user's standing agreements, sent every round to everyone: (lines, overflow)."""
    with net.lock:
        rows = net.db.execute('SELECT text FROM standing ORDER BY id').fetchall()
    lines, used, over = [], 0, 0
    for (text,) in rows:
        if used + len(text) + 1 > cap:
            over += 1
            continue
        lines.append(text)
        used += len(text) + 1
    return lines, over


def standing_list(net):
    with net.lock:
        return [dict(r) for r in net.db.execute('SELECT id, text, updated FROM standing ORDER BY id')]


def set_standing(net, texts):
    """The user writes the whole list again (settings): one agreement per entry, empty entries dropped."""
    texts = [' '.join(str(t).split())[:500] for t in texts if str(t).strip()]
    with net.lock:
        net.db.execute('DELETE FROM standing')
        net.db.executemany('INSERT INTO standing(text, created, updated) VALUES(?,?,?)', [(t, _now(), _now()) for t in texts])
    return standing_list(net)


def add_note(net, member, title, body, source=None):
    """One note she wrote about herself (<记忆> 种类 自己), kept as she wrote it. Her notes are hers to keep tidy
    (2026-11-07: old ones she had outgrown kept coming back each round and she could not take them away): the same
    title again replaces the note, the same title with nothing in it removes it. Originals are never touched."""
    title, body = str(title or '').strip()[:40], str(body or '').strip()[:800]
    if not member or not title:
        return None
    store = own_store.of(net)
    scope, keys = own_store.note_scope(net)
    space = keys[0] if keys else None
    with store.lock:
        same = store.db.execute('SELECT id FROM self_notes WHERE member=? AND title=? AND body=?' + scope,
                                (member, title, body, *keys)).fetchone()
        if same and body:
            return same[0]
        old = [r[0] for r in store.db.execute('SELECT id FROM self_notes WHERE member=? AND title=?' + scope, (member, title, *keys))]
        for note in old:  # replaced or removed: hers, by her own hand
            store.db.execute('DELETE FROM self_notes WHERE id=?', (note,))
            store.db.execute('DELETE FROM self_notes_index WHERE rowid=?', (note,))
        if not body:
            return None
        if space is None:
            note = store.db.execute('INSERT INTO self_notes(member, title, body, source, created) VALUES(?,?,?,?,?)',
                                    (member, title, body, source, _now())).lastrowid
        else:  # the shared store: which space the source original is in
            note = store.db.execute('INSERT INTO self_notes(member, title, body, source, created, space) VALUES(?,?,?,?,?,?)',
                                    (member, title, body, source, _now(), space)).lastrowid
        store.db.execute('INSERT INTO self_notes_index(rowid, words) VALUES(?,?)', (note, index_text(title + ' ' + body)))
    return note


own_notes = own_store.own_notes
search_notes = own_store.search_notes


def memory(net, member, query, label, header='', budget=3000, ceiling=None, extra=(), lane='', titles=False, trace=None,
           draw_layout=None, identity_page=None, *, english=False):
    """What one member gets this turn: what she knows (her page, her notes, the agreements), then where we are
    (bookmarks). extra: chapters the caretaker lit by meaning for this message (prelight). lane: where she answers."""
    turn = net.turn  # one turn for all of it: another lane's message may start the next one meanwhile (lanes.light)
    light(net, extra, lane=lane, turn=turn)
    lines, over = standing(net, member)
    text, shown, left = context(net, member, query, label, recent_rounds(net, net.setting('recent_rounds') + 1, lane),
                                budget=budget, ceiling=ceiling, lane=lane, turn=turn, trace=trace, draw_layout=draw_layout,
                                english=english)
    # Version 0.2 (user 2026-10-31: "醒来就记得"): what she knows, in her own voice, then where we are.
    parts = [identity_block(net, member, identity_page, english=english)] if member else []
    if lines:
        parts.append(en.standing_agreements(lines, over, english=english))
    mine = own_notes(net, member, 10 ** 6 if titles else 2)  # the first two come in full; titles: own.notes_text
    if mine:  # her handwriting; what came this turn is marked, so the next turn brings another one
        store = own_store.of(net)  # a count of its own: the spaces' turns are not comparable
        with store.lock:
            seen = store.db.execute('SELECT coalesce(max(delivered), 0) + 1 FROM self_notes').fetchone()[0]
            store.db.executemany('UPDATE self_notes SET delivered=? WHERE id=?', [(seen, r['id']) for r in mine[:2]])
    # One note takes turns every round (2026-11-14): after the bookmarks, so all that stays the same comes first
    opening = '\n\n'.join(p for p in (text, own_store.notes_text(mine, english=english)) if p)
    return Context(join_memory('\n\n'.join(p for p in parts if p), opening), lit=shown, truncated=bool(left or over), standing_overflow=over)


# Between what she knows (the base) and where we are (the opening) in a memory text; GroupChat.prompt splits there.
OPENING_MARK = '\n\n\x1d\n\n'


def join_memory(mine, opening):
    return mine + OPENING_MARK + opening if opening else mine + OPENING_MARK


def split_memory(text):
    """-> (what she knows, where we are). A text without the mark is all opening."""
    if OPENING_MARK not in (text or ''):
        return '', (text or '').strip()
    mine, _, opening = text.partition(OPENING_MARK)
    return mine.strip(), opening.strip()


def plain_memory(text):
    """The memory text without the mark, for a reader that takes it as one piece."""
    return '\n\n'.join(p for p in split_memory(text) if p)


def open_chapters(net, member, chapters, label, limit=OPEN_CHARS, *, mark=True, format_original=None, lane=''):
    """A member opens chapters: the words as they were said, by name. Opening marks them in use (in her lane)."""
    out = []
    for chapter in chapters:
        with net.lock:
            exists = net.db.execute('SELECT 1 FROM chapters WHERE id=?', (chapter,)).fetchone()
            rounds = [r[0] for r in net.db.execute('SELECT round FROM chapter_rounds WHERE chapter=? ORDER BY round', (chapter,))]
            exact = daily.rows(net.db, chapter) if daily.details(net.db, chapter) else None
        text = (round_text(net, None, label, reader=member, format_original=format_original, originals=exact) if exact is not None else
                '\n'.join(filter(None, (round_text(net, r, label, reader=member, format_original=format_original) for r in rounds))))
        if not exists or (not text and not mark):
            out.append(f'第 {chapter} 章：' + ('不在你能看的记录里。' if exists else '不存在。'))
            continue
        if len(text) > limit:  # the newest part is kept; earlier rounds can be read by original number
            cut = text[-limit:]
            text = f'（这一章很长，前面 {len(text) - limit} 字没放下，可以按原话编号去读）\n…' + cut[cut.find('\n') + 1:]
        # version 0.2: the opening gives one line; the whole bookmark comes with the words when she opens it
        card = bookmark(net, chapter, label, reader=member) if title(net, chapter) != UNWRITTEN else ''
        out.append((f'[第 {chapter} 章的书签]\n{card}\n\n' if card else '') + f'[第 {chapter} 章的原话]\n{text}')
        if mark:
            light(net, [chapter], used=True, lane=lane)
    return '\n\n'.join(out)


catch_up()  # every container opened before this layer was imported gets its tables here, once (C1)
