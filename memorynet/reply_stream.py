"""Visible reply streaming: opening freeze, tail refresh and interjection paragraphs."""
import re
import threading
import time

from .notes import hide_internals, visible_part
from .progress import actions as progress_actions, TALK, THINK


class _OpeningObserver:
    def __init__(self, base, stream, live=False):
        self.base, self.stream, self.live, self.seen = base, stream, live, set()

    def __getattr__(self, name):
        return getattr(self.base, name)

    def event(self, source, value):
        if self.stream.work and any(phase not in ('', TALK, THINK) for phase, _, _ in progress_actions(source, value)):
            self.stream.freeze()
        return self.base.event(source, value)

    def take(self, *args, **kwargs):
        items = self.base.take(*args, **kwargs)
        fresh = {item[0] for item in items} - self.seen
        if self.stream.work and fresh and not self.live:  # API text streams before delivered() acknowledges the completed request.
            self.stream.resume()
            self.seen.update(fresh)
        return items

    def delivered(self, ids):
        self.base.delivered(ids)
        if self.stream.work and self.live and set(ids) - self.seen:  # Claude acknowledges replay before streaming the response.
            self.stream.resume()
            self.seen.update(ids)


def _streamer(self, member, opening=False, *, origin=None, visible=None):
    """Throttle visible text; work openings stay separate from the finished reply."""
    state = {'text': '', 'shown': '', 'at': float('-inf'), 'timer': None, 'closed': False, 'frozen': False, 'kept': 0}
    dev, lock = self.developer_mode(), threading.RLock()
    origin = dict(origin or {})

    def refresh(close=False, freeze=False, delayed=False, force=False):
        with lock:
            if delayed:
                state['timer'] = None
            if state['closed']:
                return
            if freeze:
                state['frozen'] = True
                state['kept'] = len(visible_part(state['text']))
            if close:
                if state['timer']:
                    state['timer'].cancel()
                if opening:  # A retained opening must include its tail even when work finishes inside the throttle.
                    refresh(force=True)
                state['closed'] = True
                return
            now = time.monotonic()
            if not force and now - state['at'] < 0.08:
                if state['timer'] is None:
                    state['timer'] = threading.Timer(0.1, lambda: refresh(delayed=True))
                    state['timer'].daemon = True
                    state['timer'].start()
                return
            shown = visible_part(state['text'])
            shown = shown if dev else hide_internals(shown)
            if visible:
                shown = visible(shown)
            if (shown or state['shown']) and shown != state['shown']:
                state['shown'], state['at'] = shown, now
                held = {'held': True} if state.get('held') else {}
                self.on_event('partial', {'member': member, 'text': shown, 'opening': opening, **held, **origin})

    def on_text(piece):
        with lock:
            if not state['closed'] and not state['frozen']:
                state['text'] += piece
                refresh()

    def resume():
        with lock:
            if not state['closed']:
                state['text'] = visible_part(state['text']).rstrip() + ('\n\n' if state['text'].strip() else '')
                state['frozen'] = False
    def finish(reply):
        """Remove only the streamed final suffix; previously frozen openings/acknowledgements are committed.
        Claude's final assembler inserts paragraph whitespace absent from its deltas, so compare non-space
        characters while retaining the original prefix verbatim. Never guess a semantic acknowledgement boundary.
        """
        with lock:
            if opening and not state['closed']:
                text = visible_part(state['text'])
                final = ''.join(visible_part(reply or '').split())
                tail = list(re.finditer(r'\S', text[state['kept']:]))
                # held: the window keeps the streamed final on screen until the reply replaces it (2026-12-11: a
                # project-bound greeting vanished for the ~10 s of file checks between the stream and the reply).
                if final and ''.join(m.group() for m in tail).endswith(final):
                    state['text'] = text[:state['kept'] + tail[-len(final)].start()].rstrip()
                    state['held'] = True
                    return
                # Codex 2026-12-02: words written beside a handoff are frozen, then returned at the head of the final
                # reply (gpt_tools.with_card). When the final reply carries the frozen words too, they show there once.
                # Only when the final was streamed here too (it covers the live tail); a final that was not keeps
                # every frozen word (test_finish_clears_a_final_only_bubble_and_never_trims_a_frozen_same_word).
                live = ''.join(m.group() for m in tail)
                marks = list(re.finditer(r'\S', text))
                if live and final.endswith(live) and ''.join(m.group() for m in marks).endswith(final):
                    state['text'] = text[:marks[-len(final)].start()].rstrip()
                    state['held'] = True
    def start_work():
        nonlocal opening
        with lock:
            opening = on_text.work = True
            state['shown'] = ''
            refresh(freeze=True, force=True)

    on_text.work, on_text.start_work, on_text.finish = opening, start_work, finish
    on_text.close, on_text.freeze, on_text.resume = lambda: refresh(close=True), lambda: refresh(freeze=True), resume
    return on_text
