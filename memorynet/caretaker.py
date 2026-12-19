"""The caretaker: everything on the slow path (DESIGN 7.1 / 7.2).

One background thread, one priority queue, and fast lanes for pre-lighting: one per member, so two members starting at
once do not queue behind each other (user 2026-11-03: "没赶上，等待 500 毫秒" kept showing; "给每个成员单独一条道").
Since the new architecture (user
decisions 2026-10-31: "管家写的一概不留", "以前的那个卡片这个功能完全删除") it writes no memories of its own: it
places rounds into chapters, has their bookmarks written, gives the words their vectors, and files what a member
wrote about herself into her own notes. If its local model is down, members simply get what is already there.
"""
import itertools
import queue
import threading
import time
import traceback
import uuid
from functools import lru_cache

from . import chapters, own
from .notes import MOOD_PROMPT
from .vectors import VectorIndex, backfill_documents

PRELIGHT, USER, NOTES, MAINTAIN = 0, 1, 2, 5


class Caretaker:
    def __init__(self, net, models, autosave_seconds=30.0, lit_score=0.50, original_score=0.50, warm_score=0.45,
                 *, online=None, review=None):
        """warm_score: how close a drawing's request must be to be found by meaning (GroupChat.find_pictures)."""
        self.warm_score = warm_score
        self.net, self.models = net, models
        self._prelight_vector = lru_cache(maxsize=32)(lambda _server, text: self.models.embed([text], query=True)[0])
        # Original messages get vectors, so an old remark can be found by meaning.
        self.original_vectors = VectorIndex(net.db, net.lock, 'original_vectors')
        self.original_score, self.originals_per_turn = original_score, 2
        self.turn_originals = {}  # user message -> old originals found for it during pre-lighting
        # Chapters and bookmarks (chapters.py): placed and written here, in the background, never on the reply path.
        self.chapter_vectors = VectorIndex(net.db, net.lock, 'chapter_vectors')
        self.chapters = chapters.Builder(net, models, self.chapter_vectors)
        self.chapters.online = online
        self.review = review
        self.turn_chapters = {}  # user message -> chapters close in meaning, found during pre-lighting
        self.chapters_paused_until = 0.0  # after a model failure the idle backfill waits a while
        self.documents_after = 0.0
        self.autosave_seconds = autosave_seconds
        self.lit_score = lit_score
        self.jobs = queue.PriorityQueue()
        # Pre-lighting has its own lanes: the 0.5 s wait must never queue behind a 2-second model call, nor behind
        # another member's pre-lighting. member ('' = shared) -> {'queue', 'thread'}; a lane is made on first use.
        self.lanes, self.lanes_lock = {}, threading.Lock()
        self.prelit = {}  # member -> event of her latest pre-lighting (wait_prelit)
        self.prelit_last = None  # ((original, text), event): the same message asked for by several members is worked out once
        self.turn_lock = threading.Lock()  # turn_chapters / turn_originals are now written from several lanes
        self.order = itertools.count()
        self.stopping = threading.Event()
        self.thread = None
        self.fast = self._lane('')  # the shared lane, for callers that name no member
        # Bookmarks are written on a thread of their own (found 2026-10-31: one online call takes seconds to minutes,
        # and on the caretaker's thread her own notes, the mood check and placing rounds all waited behind it).
        self.writer_thread = None
        self.write_bookmarks = True  # tests may turn the background writer off and write by hand (_chapters)
        self.last_save = time.monotonic()
        self.status = {'state': 'stopped', 'done': 0, 'failed': 0, 'errors': [], 'model': 'unknown'}

    # ----- lifecycle ---------------------------------------------------------------------------
    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.stopping.clear()
        self.thread = threading.Thread(target=self._loop, name='memorynet-caretaker', daemon=True)
        self.thread.start()
        with self.lanes_lock:
            for member, lane in self.lanes.items():
                self._start_lane(member, lane)
        self.chapters.cancel.clear()
        if self.write_bookmarks:
            self.writer_thread = threading.Thread(target=self._write_loop, name='memorynet-bookmarks', daemon=True)
            self.writer_thread.start()
        self.fast.put(('warmup', None, None))  # a cold model takes ~0.3 s for its first query; pay that now
        self.status['state'] = 'running'

    def stop(self, save=True, timeout=30, stop_models=True):
        self.stopping.set()
        self.chapters.cancel.set()  # an online call in progress is given up, not waited for
        self.jobs.put((-1, next(self.order), None, ()))
        with self.lanes_lock:
            lanes = list(self.lanes.values())
        for lane in lanes:
            if lane['thread'] and lane['thread'].is_alive():  # a stale stop mark would end the lane after a restart
                lane['queue'].put(None)
        for thread in [self.thread] + [lane['thread'] for lane in lanes]:
            if thread:
                thread.join(timeout)
        if self.writer_thread:
            self.writer_thread.join(5)  # it was told to give up its call; a CLI it started is ended by the job object
        if save:
            self.net.save()
        if stop_models:  # switching spaces keeps the local models running for the next caretaker
            self.models.stop()
        self.status['state'] = 'stopped'

    def wait_idle(self, timeout=60):
        """For tests and shutdown: block until every queued job has finished."""
        end = time.monotonic() + timeout
        with self.lanes_lock:
            lanes = [lane['queue'] for lane in self.lanes.values()]
        for q in lanes + [self.jobs]:
            with q.all_tasks_done:
                while q.unfinished_tasks:
                    left = end - time.monotonic()
                    if left <= 0:
                        return False
                    q.all_tasks_done.wait(left)
        return self.jobs.unfinished_tasks == 0  # the fast lane can queue follow-up work

    def _put(self, priority, name, *args):
        self.jobs.put((priority, next(self.order), name, args))

    def _loop(self):
        while not self.stopping.is_set():
            try:
                priority, _, name, args = self.jobs.get(timeout=1)
            except queue.Empty:
                self._idle()
                continue
            try:
                if name:
                    getattr(self, name)(*args)
                    self.status['done'] += 1
            except Exception as exc:  # one bad job must never stop the caretaker
                self.status['failed'] += 1
                self.status['errors'] = (self.status['errors'] + [f'{name}: {exc}'])[-20:]
                self.status['last_trace'] = traceback.format_exc(limit=3)
            finally:
                self.jobs.task_done()
            if self.jobs.empty():
                self._idle()

    def _lane(self, member):
        """The pre-lighting queue of one member ('' or None: the shared lane); made, and started if running, on first use."""
        key = member or ''
        with self.lanes_lock:
            lane = self.lanes.get(key)
            if lane is None:
                lane = self.lanes[key] = {'queue': queue.Queue(), 'thread': None}
            if self.thread is not None and self.thread.is_alive() and not self.stopping.is_set():
                self._start_lane(key, lane)
            return lane['queue']

    def _start_lane(self, member, lane):
        """Called with lanes_lock held."""
        if lane['thread'] and lane['thread'].is_alive():
            return
        name = 'memorynet-prelight' + ('-' + member if member else '')
        lane['thread'] = threading.Thread(target=self._fast_loop, args=(lane['queue'],), name=name, daemon=True)
        lane['thread'].start()

    def _fast_loop(self, lane):
        while True:
            item = lane.get()
            try:
                if item is None or self.stopping.is_set():
                    if item is not None and item[1]:
                        item[1].set()
                    if item is None:
                        return
                    continue
                text, done, original = item
                if text == 'warmup' and done is None:
                    if not self._embed_server_ready():
                        continue
                    try:
                        self.models.embed(['预热'], query=True)
                        self.status['model'] = 'ok'
                    except Exception as exc:
                        self.status['model'] = 'down: ' + str(exc)[:200]
                    continue
                self._prelight(text, done, original)
                self.status['done'] += 1
            except Exception as exc:
                self.status['failed'] += 1
                self.status['errors'] = (self.status['errors'] + [f'_prelight: {exc}'])[-20:]
            finally:
                lane.task_done()

    def _idle(self):
        if self.net.dirty and time.monotonic() - self.last_save >= self.autosave_seconds:
            self.save_now()
        if time.monotonic() >= self.chapters_paused_until:  # older rounds get their chapters a few at a time
            self._chapters(batch=8, bookmarks=0)  # placing only: bookmarks are the writer thread's
        if time.monotonic() >= self.documents_after and not self.stopping.is_set():
            self._fill_search_documents()

    def _fill_search_documents(self):
        store = own.of(self.net)
        sources = [(store, 'self_notes'), (self.net, 'work_import_chapters'), (self.net, 'work_import_lines')]
        if getattr(self.net, 'own_life', False):
            sources.extend(((store, 'external_memory'), (store, 'life_experiences')))
        indexed = 0
        try:
            for source, table in sources:
                if self.stopping.is_set():
                    break
                indexed += backfill_documents(source, table, self.models)
        except Exception:
            self.documents_after = time.monotonic() + 30  # Missing models must not hold up other caretaker jobs.
        else:
            self.documents_after = time.monotonic() + (2 if indexed else 10)

    def save_now(self):
        """Changes are on disk as they happen (net.py); this folds the write-ahead log back now and then."""
        self.net.save()
        self.last_save = time.monotonic()

    # ----- what the app calls (all return immediately) -----------------------------------------
    def observe_user(self, original, text, extract=True, member=None):
        """A new user message: find chapters and old remarks close in meaning. Returns an event set when that is
        finished (or has failed), so the app can wait a bounded moment for it (user decision: at most 0.5 s).
        member: whose round this is; her pre-lighting runs on her own lane (wait_prelit), never behind another's."""
        done = self.prelight(text, original, member)
        self._put(NOTES, '_embed_original', original, text, done)
        self._put(MAINTAIN, '_chapters', 40, 0)  # the round before this one is finished: it can be placed now
        return done

    def prelight(self, text, original=None, member=None):
        """Pre-lighting alone, on the member's lane: nothing is embedded or kept as an original (a trial's input).
        Several members invited to the same message share one pre-lighting: four identical queries at once on the one
        local model made every lane miss the wait (2026-11-05, "没赶上，等待 503 毫秒" with all four in a round)."""
        key = (original, text)
        with self.lanes_lock:
            last = self.prelit_last
            if original is not None and last is not None and last[0] == key:
                self.prelit[member or ''] = last[1]
                return last[1]
            done = threading.Event()
            done.prelight_key = key
            done.prelight_id = uuid.uuid4().hex
            done.prelight_queued = time.perf_counter()
            self.prelit[member or ''] = done
            self.prelit_last = (key, done)
        self._lane(member).put((text, done, original))
        return done

    def wait_prelit(self, member=None, timeout=0.5, done=None):
        """Wait at most `timeout` seconds for this member's latest pre-lighting only. True when it is finished (or
        none was asked for); False when it did not catch up, and the round goes on with what is already there.
        Passing the returned event pins the wait to that request even if the member starts another round."""
        if done is None:
            with self.lanes_lock:
                done = self.prelit.get(member or '')
        return True if done is None else done.wait(timeout)

    def search_vector(self, text, member, timeout=1.5):
        if not text.strip() or not self.thread or not self.thread.is_alive() or self.stopping.is_set():
            return None
        done = threading.Event()
        self._lane(member).put((text[:1400], done, None))
        return getattr(done, 'search_vector', None) if done.wait(timeout) else None

    def observe_reply(self, member, original, items, user_original=None):
        """What a member wrote about herself this round (<记忆> of kind 自己, split by notes.split_notes): her own
        notes, kept as she wrote them. Nothing else is taken (user decision 2026-10-31)."""
        self._put(NOTES, '_embed_original', original, None)
        self._put(NOTES, '_reopen', original)
        for item in items:
            if item.get('kind') == 'self':
                self._put(NOTES, '_write_note', member, original, item)

    def keep_note(self, member, original, item):
        """One note she wrote about herself outside an answer the group sees (a joint draft, a quiet catch-up)."""
        self._put(NOTES, '_write_note', member, original, item)

    def _reopen(self, original):
        self.chapters.reopen(original)  # a late reply to a round already in a written chapter

    def judge_mood(self, text, on_upset):
        """Whether the user's work message sounds upset (notes.MOOD_PROMPT), for the companion only: on_upset is
        called when it does. Nothing is written, and a down model just skips it: a late guess is useless."""
        if len(text.strip()) >= 2:
            self._put(NOTES, '_judge_mood', text, on_upset)

    def _judge_mood(self, text, on_upset):
        value = self.models.chat_json(MOOD_PROMPT.format(text=text[:500]), max_tokens=30)
        if str((value or {}).get('波动', '')).strip() == '大':
            on_upset()

    def _chapters(self, batch=40, bookmarks=3):
        """Place finished rounds into chapters, then write the bookmarks that are missing or out of date."""
        try:
            self.chapters.label = lambda m: self.net.labels.get(m, m)
            chapters.index_originals(self.net, batch * 25)  # the words index: no model needed, quick
            placed = self.chapters.place_pending(batch)
            written = self._write_some(bookmarks) if bookmarks else 0
            self.status['chapters'] = {'placed': placed, 'written': written}
        except Exception as exc:  # the model is down: try again in a while, nothing is lost
            self.chapters_paused_until = time.monotonic() + 30
            self.status['errors'] = (self.status['errors'] + [f'_chapters: {exc}'])[-20:]

    def _write_some(self, limit):
        """Write up to `limit` stale bookmarks. A chapter's own failure (an unusable answer) counts against that
        chapter; the writers being paused, busy or offline counts against none of them."""
        written = 0
        for c in self.chapters.stale(limit):
            if self.chapters.paused() or self.stopping.is_set():
                break
            try:
                ok = self.chapters.write(c)
            except Exception as exc:
                ok = False
                self.status['errors'] = (self.status['errors'] + [f'bookmark #{c}: {exc}'])[-20:]
            if ok:
                written += 1
                self.chapters.failures.pop(c, None)
            elif ok is False:
                self.chapters.failed(c)
            else:
                break  # not now (paused, busy, offline): the writer waits, no chapter is blamed
        return written

    def _write_loop(self):
        """The bookmark writer: one at a time, in the background, never on the caretaker's thread."""
        while not self.stopping.wait(2):
            try:
                if not self.chapters.paused():
                    self._write_some(1)
                if self.review and not self.stopping.is_set():
                    self.review(self.chapters.cancel)
            except Exception as exc:  # never stops the writer
                self.status['errors'] = (self.status['errors'] + [f'_write_loop: {exc}'])[-20:]

    def maintain(self):
        self._put(MAINTAIN, '_chapters', 40, 0)
        self._put(MAINTAIN, '_embed_missing_originals')

    # ----- jobs ----------------------------------------------------------------------------------
    def _embed_server_ready(self):
        """The search weights are here. The light edition downloads them later (12-13): until then keyword search
        carries every turn, and nothing is logged as a failure over and over."""
        server = getattr(self.models, 'embed_server', None)
        if server is None or server.weights_ready():
            if self.status.get('model') == 'missing':
                self.status['model'] = 'ok'
            return True
        self.status['model'] = 'missing'
        return False

    def _prelight(self, text, done=None, original=None):
        steps = {}
        mark = time.perf_counter()
        completed = False
        try:
            if not self._embed_server_ready():
                return
            # A repeated task can reuse its vector; search the current space and lane again.
            vec = self._prelight_vector(getattr(self.models, 'embed_server', self.models), text)
            steps['embed'] = time.perf_counter() - mark
            if done is not None and original is None:
                done.search_vector = vec
            if original is not None:  # chapters close in meaning; lit when this turn's memories are put together
                lit = [c for c, s in self.chapter_vectors.search(vec, k=4) if s >= self.lit_score]
                with self.turn_lock:
                    self.turn_chapters[int(original)] = lit
                    while len(self.turn_chapters) > 50:
                        self.turn_chapters.pop(next(iter(self.turn_chapters)))
                steps['chapters'] = time.perf_counter() - mark
                # Old remarks that match, skipping what the members already get as recent chat.
                skip = self.net.care_recent_rounds(chapters.lane_of(self.net, original))  # her lane's recent chat
                found = [(n, round(s, 3)) for n, s in self.original_vectors.search(vec, k=self.originals_per_turn + 4, exclude=skip)
                         if s >= self.original_score][:self.originals_per_turn]
                with self.turn_lock:
                    self.turn_originals[int(original)] = found
                    while len(self.turn_originals) > 50:
                        self.turn_originals.pop(next(iter(self.turn_originals)))
                steps['originals'] = time.perf_counter() - mark
            completed = True
        finally:
            self.status['last_prelight_ms'] = {k: round(v * 1000) for k, v in steps.items()}
            if done:
                # Keep this request's result on its own event; the shared status can belong to another round.
                done.prelight_result = {
                    'completed': completed,
                    'cumulative_ms': {k: round(v * 1000, 3) for k, v in steps.items()},
                    'total_ms': round((time.perf_counter() - getattr(done, 'prelight_queued', mark)) * 1000, 3),
                }
                done.set()

    def _write_note(self, member, original, item):
        chapters.add_note(self.net, member, item.get('title', ''), item.get('body', ''), original)

    def _embed_original(self, original, text=None, after=None):
        if after is not None:  # the round is waiting on the pre-lighting query: do not compete with it for the model
            after.wait(2)
        text = text if text is not None else self.net.care_original_text(original)
        if text and self._embed_server_ready():
            self.original_vectors.put(original, self.models.embed([text[:1500]])[0])

    def _embed_missing_originals(self, batch=32):
        if not self._embed_server_ready():
            return
        with self.net.lock:
            missing = [r[0] for r in self.net.db.execute(
                'SELECT id FROM originals WHERE id NOT IN (SELECT node FROM original_vectors) ORDER BY id DESC LIMIT ?', (batch,))]
        texts = [(i, self.net.care_original_text(i)) for i in missing]
        texts = [(i, t[:1500]) for i, t in texts if t]
        if texts:
            for (i, _), vec in zip(texts, self.models.embed([t for _, t in texts])):
                self.original_vectors.put(i, vec)
        if len(missing) == batch:
            self._put(MAINTAIN, '_embed_missing_originals')
