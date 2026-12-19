"""A life chat the room has left: today's words still get their bookmark once the chat has been quiet.

Leaving a life chat stops its caretaker, so words said there less than IDLE_SECONDS before were only bookmarked
when the chat was opened again, and a proactive turn there saw them only as the last few lines (Codex review
2026-12-04). While the app is open, a timer opens that chat's net, writes what is due, and closes it again.
Opening a chat and stopping its background writer share the same lock. A temporary borrower restores the existing
retry after closing the net. New chat messages start a fresh quiet period.
"""
import contextlib
import functools
import threading
import time

from . import chapters, life_chapters
from .life_photos import LifeGone
from .net import MemoryNet
from .vectors import VectorIndex

MARGIN = 5   # seconds after the chat has gone quiet
TRIES = 3    # a writer busy or offline: tried again after another quiet stretch, at most this often
JOIN_SECONDS = 30
STILL_WRITING = '这个聊天还在后台整理，等一会儿再打开。'


class StillWriting(RuntimeError):
    pass


def left(room, space_id, net):
    """The room is done with this life chat's net (still open): a timer when words are still due, counted from the
    last word said there, not from now."""
    if life_chapters.due_today(net):
        due = time.time() + life_chapters.quiet_in(net) + MARGIN
        with room.leftover['lock']:
            _schedule(room, space_id, due, TRIES)


def _schedule(room, space_id, due, tries):  # under room.leftover['lock']
    timer = threading.Timer(max(0, due - time.time()), write, (room, space_id, tries))
    timer.daemon = True
    timer.due, timer.tries = due, tries
    old = room.leftover['timers'].pop(space_id, None)
    if old:
        old.cancel()
    room.leftover['timers'][space_id] = timer
    timer.start()


def settle(room, space_id=None):
    """Before a life chat's net is opened (space_id), or before the app closes (None: all of them): no timer is left
    for it, and a writer at work gives up its call and has closed the net when this returns. -> what was taken, for
    resume when the opening is refused. A writer that does not stop in time: what was taken is given back and
    RuntimeError, the net is not opened beside it. Called without busy_lock held: the writer asks who is answering
    (GroupChat._answering) under it; life_lock may be held, the writer needs it only before it starts."""
    with room.leftover['lock']:
        keys = [space_id] if space_id else [*room.leftover['timers'], *room.leftover['writing']]
        held, busy = [], []
        for key in dict.fromkeys(keys):
            timer = room.leftover['timers'].pop(key, None)
            if timer:
                timer.cancel()
                held.append((key, timer.due, timer.tries))
            writing = room.leftover['writing'].get(key)
            if writing and writing[0] is not threading.current_thread():
                writing[1].cancel.set()  # under the lock: it can no longer put a retry back (write's finally)
                held.append((key, time.time() + MARGIN, writing[2]))
                busy.append(writing[0])
    end = time.monotonic() + JOIN_SECONDS
    for thread in busy:
        thread.join(max(0, end - time.monotonic()))
    if any(thread.is_alive() for thread in busy):
        resume(room, held)
        raise StillWriting(STILL_WRITING)
    return held


def resume(room, held):
    """Restore timers with their original deadline and retry count unless they have already been replaced."""
    with room.leftover['lock']:
        for space_id, due, tries in held:
            if space_id not in room.leftover['timers']:
                _schedule(room, space_id, due, tries)


@contextlib.contextmanager
def opening(room, space_id):
    """Keep the writer out through room registration. Settle before taking busy_lock, which the writer may need."""
    with room.life_lock:
        held = settle(room, space_id) if space_id != room.space_id and room.spaces.is_life(space_id) else []
        try:
            yield
        except BaseException:
            resume(room, held)
            raise


def _last_chat_original(net):
    with net.lock:
        return net.db.execute('SELECT max(id) FROM originals WHERE session NOT IN (?,?)',
                              life_chapters.OUTSIDE_CHAT).fetchone()[0]


@contextlib.contextmanager
def borrow(room, space_id, folder):
    """With life_lock held, pause the writer until the temporary net has closed."""
    held = settle(room, space_id)
    try:
        with contextlib.closing(room._bind(MemoryNet(folder))) as net:
            last_original = _last_chat_original(net)
            was_due = bool(held) or life_chapters.due_today(net)
            try:
                yield net
            finally:
                # The final bubble can make an existing original due even if no new row was added.
                if _last_chat_original(net) != last_original or not was_due:
                    left(room, space_id, net)
    finally:
        resume(room, held)


def _online_only(writer, prompt, cancel=None):
    """The local model does not give up when the chat is opened, and would write into its net after: never here."""
    try:
        return writer(prompt, cancel)
    except chapters.NoWriter:
        raise RuntimeError('没有连上能写书签的联网成员。') from None


def write(room, space_id, tries):
    me = threading.current_thread()
    with room.life_lock:  # the rooms share it: no room opens this chat while it is being opened here
        with room.leftover['lock']:
            if room.leftover['timers'].get(space_id) is not me:  # settled or replaced meanwhile
                return
            del room.leftover['timers'][space_id]
            if room.leftover['writing'].get(space_id):  # an earlier writer still closing: after it
                _schedule(room, space_id, time.time() + MARGIN, tries)
                return
            if room.closed:  # the room that left it was closed since: another one writes it
                room = next(iter(room.open_rooms()), None)
            if room is None or any(r.space_id == space_id for r in room.open_rooms()):
                return  # app closing, or open again: its own caretaker writes it
            try:
                folder = room._life_folder(space_id)
            except LifeGone:
                return
            net = room._bind(MemoryNet(folder))
            roster = room.spaces.get(space_id)['members']
            net.labels = {m: room.label(m) for m in [*roster, *room.work_members]}
            builder = chapters.Builder(net, room.models, VectorIndex(net.db, net.lock, 'chapter_vectors'))
            builder.online = functools.partial(_online_only, functools.partial(room._online_writer, net=net, life=True))
            room.leftover['writing'][space_id] = (me, builder, tries)
    again = False
    try:
        builder.place_pending()
        for chapter in builder.stale(5):
            if builder.cancel.is_set():
                break
            if builder.write(chapter) is not True:
                again = True
                break
        else:  # e.g. a reply still being delivered there: today waits for it
            again = life_chapters.due_today(net)
    finally:
        try:
            net.save()
        finally:
            try:
                net.db.close()
            finally:
                with room.leftover['lock']:  # one step with settle: a retry is put back only if nobody settled it
                    room.leftover['writing'].pop(space_id, None)
                    if again and tries > 1 and not builder.cancel.is_set():
                        _schedule(room, space_id, time.time() + life_chapters.IDLE_SECONDS, tries - 1)
