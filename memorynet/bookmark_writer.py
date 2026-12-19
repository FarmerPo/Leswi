"""Bookmark-only request settings; shared chat connections and their choices never change."""
import copy
import threading

from . import chapters
from .accounting import Accounting

from .model_choices import asked_effort, default_model, known_efforts, lowest_effort


def subscription(conn):
    """Use the actual connection's billing channel, not the member's name or provider."""
    try:
        return getattr(conn, 'billing', None) == 'subscription'
    except Exception:
        return False  # An unreadable channel is never promoted to subscription priority.


def prepare(room, member):
    """Snapshot this room's selected model and its lowest confirmed non-off effort.

    An unknown capability is not permission to send the channel's default (which may turn thinking off or spend
    much more). The caller tries the next existing eligible writer, and retries later if nobody can write.
    """
    conn = copy.copy(room.work_members[member])
    if not getattr(conn, 'model', None):
        model = default_model(room, member, conn)
        if not model:
            raise ValueError('暂时无法确认当前模型及其最低思考档。')
        conn.model = model  # Freeze the resolved default for this request as well as its capability lookup.
    efforts = known_efforts(room, member, conn)
    minimum = lowest_effort(efforts or ())
    if not minimum:
        raise ValueError('当前模型没有已确认的非关闭思考档，暂不用于写书签。')
    conn.effort = minimum
    conn.plain = True
    conn.text_only = True  # CLI: no built-in web, files, commands, hooks or user-configured tools either.
    conn.mcp_servers = {}
    return conn


def write(room, prompt, cancel=None, *, net=None, life=None):
    """Call existing eligible writers, subscription first; cancelled/failed calls never change chat settings."""
    if cancel is not None and cancel.is_set():
        raise RuntimeError('已停止。')
    able = room._writers(life)
    if not able:
        raise chapters.NoWriter('没有连上能写书签的联网成员。')
    busy = room._answering()
    busy_candidates = set(able).intersection(busy)
    free = [m for m in able if m not in busy]
    if not free:
        raise chapters.Busy('能写书签的成员都在回答你。')
    last = None
    for m in free:
        if cancel is not None and cancel.is_set():
            break
        if m in room._answering():
            busy_candidates.add(m)
            continue
        try:
            conn = prepare(room, m)
        except Exception as exc:
            last = exc
            continue  # Never guess a model's effort or silently send its default.
        if cancel is not None and cancel.is_set():
            break
        stop = threading.Event()
        timer = threading.Timer(room.WRITE_SECONDS, stop.set)
        timer.daemon = True
        timer.start()
        def watch(stop=stop):  # the caretaker stopping gives the call up too; ends with the call
            while not stop.wait(1):
                if cancel is not None and cancel.is_set():
                    stop.set()
        threading.Thread(target=watch, daemon=True).start()
        try:
            with asked_effort(conn.effort):  # Override any outer home/companion effort for this call only.
                # Capability/default-model lookup can take seconds; the initial free list is no longer enough.
                if m in room._answering():
                    raise chapters.Busy('能写书签的成员正在回答你。')
                return Accounting(net or room.net, m, 'chat').send(conn, prompt, stop), m
        except Exception as exc:  # this one cannot now: the next
            if isinstance(exc, chapters.Busy):
                busy_candidates.add(m)
            else:
                last = exc
            if cancel is not None and cancel.is_set():
                break
        finally:
            timer.cancel()
            stop.set()
    if cancel is not None and cancel.is_set():
        raise RuntimeError('已停止。')
    if busy_candidates:
        # A busy candidate has not failed: retry soon regardless of later candidates' capability/send failures.
        raise chapters.Busy('能写书签的成员正在回答你。')
    raise RuntimeError(f'现在没有能写书签的联网成员：{last}')
