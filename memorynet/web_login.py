"""A built-in member's sign-in from the page: the box that waits on it (openConnect) hears only this one sign-in."""

import threading
import time

# One sign-in per member at a time (Codex 11-28: every reopened box started its own window and its own polling,
# each poll a command line). A box opened again takes the running one over by ticket, her window stays the one;
# only "sign in again" (body 'again') or "check again" replaces a waiting one. Her own sign-in cannot be stopped.
_jobs = {}
_lock = threading.Lock()
INSTALL_WARN = 900  # seconds of installing before the box says it is taking long


class _Job:
    def __init__(self, ticket, check):
        self.ticket = ticket  # the box it reports to; a newer box for the same member takes it over
        self.stop = threading.Event()
        self.check = check  # only a look ("check again"): no window of hers to follow, a sign-in replaces it
        self.signing = not check  # her own sign-in (window, browser) still running: that one cannot be stopped from here
        self.install_warning = None


def start(web, chat, body):
    m = body['member']
    # every member's card is shown in the settings, also from the life area (Codex 11-22: there it said no such member)
    connector = dict(chat.work_members, **chat.companions)[m]
    if not hasattr(connector, 'login'):
        return {'ok': False, 'settings': True}
    who, space, ticket, check = chat.label(m), chat.space_id, str(body.get('ticket') or ''), bool(body.get('check'))
    with _lock:
        job = _jobs.get(m)
        # her sign-in is still open somewhere: this box follows it, no second window (Codex 11-28: closing only
        # Leswi's box and opening it again started a second official window beside the first). A running "check
        # again" opened no window, so a sign-in asked for now starts one (Codex 11-28: the box pointed at none).
        if job and not job.check and (job.signing or not (check or body.get('again'))):
            job.ticket = ticket
            warning = job.install_warning if job.signing else None
            web.hub.put('login_step', {'member': m, 'ticket': ticket, 'retry': not job.signing,
                                       'text': warning or f'{who} 的登录还在进行，在已经打开的窗口里登完就行。'})
            return {'ok': True}
        if job:
            job.stop.set()  # the older waiting gives way to this one
        job = _jobs[m] = _Job(ticket, check)

    def step(text=None, **more):  # to the waiting box, by ticket (Codex 11-28: matching notices by name mixed members up)
        web.hub.put('login_step', {'member': m, 'ticket': job.ticket, 'text': text, **more})

    def tell(text):  # the room keeps its notice as before
        web.room_notice(space, text)
        step(text)

    def finish():
        with _lock:
            if _jobs.get(m) is job:
                del _jobs[m]

    def failed(text):
        finish()
        tell(text)
        step(done=True, failed=True)  # the box offers to sign in again, not just to look
        web.check_members(m)

    def work():
        window = None
        if not check:
            try:
                window = connector.login(**({'emit': tell} if m == 'gpt' else {}))
                if m == 'gpt' or not hasattr(window, 'poll'):
                    window = None
                if window:
                    tell(f'这台电脑还没装 {who}，已打开窗口先装官方程序，装好接着登录，完成后回到这里。')
                elif m != 'gpt':
                    tell(f'已打开 {who} 的官方登录窗口，完成后回到这里。')
            except Exception as exc:
                job.signing = False
                return failed(f'{who} 登录没有完成：{exc}')
            # Still installing: a box opened again follows this same install (Codex 12-09: "sign in again" started
            # a second one); only an install that has ended offers a new one. It ends when its installer returns or
            # its window closes, not when the command shows up on disk or after a while (Codex 12-09: either let a
            # second installer run beside the first). A long one only says so; the user closes it to start over.
            deadline = time.time() + INSTALL_WARN
            while window and window.installing():
                if window.poll() is not None:
                    break
                if deadline and time.time() >= deadline:
                    deadline = None
                    warning = f'{who} 装了 15 分钟还没装完。看一眼安装窗口；要重新装，先关掉那个窗口，再点「重新登录」。'
                    web.room_notice(space, warning)
                    with _lock:
                        job.install_warning = warning
                        step(warning)
                time.sleep(2)
            with _lock:
                job.signing = False
            if window and (window.poll() is not None or not connector.installed()):
                return failed(f'{who} 没有装好：可能是网络问题，或者安装窗口被关掉了。'
                              '看一眼窗口里的提示，网络正常后点「重新登录」再试。')
            if window:
                tell(f'{who} 装好了，在同一个窗口里接着登录，完成后回到这里。')
        # GPT is signed in when sign_in returns; a command-line login ends in its own window, so ask for a while
        # (Codex 11-28: a few checks gave up before the user had finished there). "Check again" asks once.
        deadline = time.time() + (0 if check else 15 if m == 'gpt' else 300)
        while True:
            try:
                ok, text = connector.status()
            except Exception as exc:
                ok, text = False, str(exc)[:80]
            # the install window stays open for the login; closed, there is nothing more to wait for
            if ok or time.time() >= deadline or (window and window.poll() is not None) or job.stop.wait(5):
                break
        # Still the member's sign-in, and publishing, under one lock: a newer one replacing this between the two
        # asks for itself, and this late answer is dropped (Codex 11-28: it still reached the member list).
        with _lock:
            if _jobs.get(m) is not job:
                return
            del _jobs[m]
            # this same answer goes to the member list first, so the box never closes on a list still saying "not signed in"
            web.record_status(m, ok, text)
            step(None if ok else f'还没查到 {who} 登上。登好了的话，点「再查一次」；登录窗口关掉了，就点「重新登录」。', ok=bool(ok), done=True)

    threading.Thread(target=work, daemon=True).start()
    return {'ok': True}
