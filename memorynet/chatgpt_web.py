"""GPT drawing through the ChatGPT website (user decision 2026-10-27: for testing; later users bring an API key).

Ported from AI_Workbench 0.12.50 chatgpt_browser.py, which worked on this computer. Same rules:
- a dedicated browser profile of Leswi's own; nothing is read from the user's normal browser;
- the user signs in once by hand in an ordinary window (no automation while signing in, no CAPTCHA bypass);
- every drawing starts in a new conversation; a click on "send" is never repeated automatically;
- only the original picture from the page's own download button is taken, never a page thumbnail.
Playwright lives in Leswi's vendor folder (vendor/web) and drives the installed Edge; no browser is downloaded.
All Playwright objects stay on one worker thread.
"""
import concurrent.futures
import os
import pathlib
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import urlsplit

from .paths import data_dir, find_edge, runtime_dir

EDITOR = '#prompt-textarea, textarea[data-testid="prompt-textarea"], [contenteditable="true"][data-testid="prompt-textarea"]'
SEND = 'button[data-testid="send-button"], button[aria-label="Send prompt"], button[aria-label="发送提示"]'
STOP = 'button[data-testid="stop-button"], button[aria-label="Stop streaming"], button[aria-label="停止生成"]'
ACCOUNT = ('button[data-testid="profile-button"], button[data-testid="accounts-profile-button"], button[aria-label="Open profile menu"], '
           'button[aria-label="打开个人资料菜单"], [data-testid="accounts-profile-button"], [data-testid="profile-button"]')
LOGIN = re.compile(r'^(Log in|Sign in|登录|登入)$', re.I)
DOWNLOAD = re.compile(r'^(Download|Download image|Download this image|下载|下载图片|保存图片)$', re.I)


class UserError(RuntimeError):
    pass


def profile():
    return data_dir() / 'chatgpt-web'


def browser():
    edge = find_edge()
    if not edge:
        raise UserError('没有找到 Edge 浏览器，GPT 网页画图用不了。')
    return edge


def has_visible(locator):
    return any(locator.nth(i).is_visible() for i in range(min(locator.count(), 20)))


def check(cancel):
    if cancel is not None and cancel.is_set():
        raise UserError('已停止。如果请求已经发出，可以在 ChatGPT 网页里看结果。')


class Bridge:
    def __init__(self):
        self.jobs, self.context, self.page, self.pw = queue.Queue(), None, None, None
        self.phase = ''
        threading.Thread(target=self._loop, name='leswi-chatgpt-web', daemon=True).start()

    def submit(self, kind, **kwargs):
        future = concurrent.futures.Future()
        self.jobs.put((kind, kwargs, future))
        return future

    def _loop(self):
        while True:
            kind, kwargs, future = self.jobs.get()
            try:
                future.set_result({'status': self.status, 'draw': self.draw, 'close': self.close}[kind](**kwargs))
            except Exception as exc:  # Playwright messages can contain page content: say only where it failed
                future.set_exception(exc if isinstance(exc, UserError) else
                                     UserError(f'ChatGPT 网页在「{self.phase or "连接"}」这一步出错（{type(exc).__name__}）。'))

    # ----- browser ---------------------------------------------------------------------------------
    def _start(self):
        if self.context:
            try:
                if not self.page.is_closed():
                    return
            except Exception:
                pass
            self.close()
        self.phase = '启动浏览器'
        lib = runtime_dir() / 'vendor' / 'web'
        if str(lib) not in sys.path:
            sys.path.insert(0, str(lib))
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            raise UserError('网页组件没有装好（vendor/web），GPT 网页画图用不了。')
        if not self.pw:
            self.pw = sync_playwright().start()
        profile().mkdir(parents=True, exist_ok=True)
        try:
            self.context = self.pw.chromium.launch_persistent_context(
                str(profile()), executable_path=str(browser()), headless=False, accept_downloads=True,
                chromium_sandbox=True,  # Playwright otherwise adds --no-sandbox (unsafe; Google refuses such windows)
                viewport={'width': 1200, 'height': 850}, args=['--no-first-run', '--disable-sync'])
        except Exception as exc:
            raise UserError('浏览器没能启动。如果“登录 ChatGPT 网页”那个窗口还开着，请先关掉它再试。') from exc
        pages = [p for p in self.context.pages if not p.is_closed()]
        self.page = next((p for p in pages if urlsplit(p.url).hostname == 'chatgpt.com'), pages[0] if pages else self.context.new_page())
        self.page.set_default_timeout(5000)
        if urlsplit(self.page.url).hostname != 'chatgpt.com':
            self._home()

    def _home(self):
        self.phase = '打开 ChatGPT'
        try:
            self.page.goto('https://chatgpt.com/', wait_until='domcontentloaded', timeout=30000)
        except Exception as exc:  # a slow page can already be usable
            if 'timeout' not in str(exc).lower():
                raise

    def close(self):
        try:
            if self.context:
                self.context.close()
        except Exception:
            pass
        self.context = self.page = None
        return True

    def _editor(self):
        p = self.page
        for query in (lambda: p.locator(EDITOR),
                      lambda: p.get_by_placeholder(re.compile(r'^(询问|詢問|Ask)\s*ChatGPT', re.I)),
                      lambda: p.get_by_role('textbox', name=re.compile(r'(询问|詢問|Ask)\s*ChatGPT', re.I)),
                      lambda: p.locator('[contenteditable="true"][role="textbox"], main [contenteditable="true"], form textarea')):
            loc = query()
            visible = [loc.nth(i) for i in range(min(loc.count(), 20)) if loc.nth(i).is_visible()]
            if len(visible) == 1:
                return visible[0]
        return None

    def _send_button(self, editor):
        for query in (lambda: self.page.locator(SEND),
                      lambda: self.page.get_by_role('button', name=re.compile(r'^(Send|Send message|Send prompt|Submit|发送|发送消息|发送提示|提交)$', re.I)),
                      lambda: editor.locator('xpath=ancestor::form[1]').locator('button[type="submit"]')):
            loc = query()
            visible = [loc.nth(i) for i in range(min(loc.count(), 20)) if loc.nth(i).is_visible()]
            if len(visible) == 1:
                return visible[0]
        return None

    def _signed_in(self):
        p = self.page
        on_site = urlsplit(p.url).hostname == 'chatgpt.com'
        account = has_visible(p.locator(ACCOUNT)) or has_visible(p.locator('a[href^="/c/"]'))
        login = has_visible(p.get_by_role('button', name=LOGIN)) or has_visible(p.get_by_role('link', name=LOGIN))
        return on_site and self._editor() is not None and account and not login

    def _await_sign_in(self, cancel=None, seconds=45):
        self.phase = '确认登录'
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            check(cancel)
            if self._signed_in():
                return
            self.page.wait_for_timeout(500)
        self.close()
        raise UserError('ChatGPT 网页还没登录。请在设置里点“登录 ChatGPT 网页”，登录完关掉那个窗口再试。')

    def status(self):
        self._start()
        self._await_sign_in(seconds=20)
        return '已登录'

    def _minimize(self):
        try:
            session = self.context.new_cdp_session(self.page)
            window = session.send('Browser.getWindowForTarget')
            session.send('Browser.setWindowBounds', {'windowId': window['windowId'], 'bounds': {'windowState': 'minimized'}})
            session.detach()
        except Exception:
            pass

    def _scope(self):
        replies = self.page.locator('[data-message-author-role="assistant"]')
        if replies.count():
            article = replies.last.locator('xpath=ancestor::article[1]')
            return article if article.count() else replies.last
        turns = self.page.locator('article[data-testid^="conversation-turn-"]').filter(
            has_not=self.page.locator('[data-message-author-role="user"]'))
        return turns.last if turns.count() else None

    def _download_button(self, scope):
        for role in ('button', 'link', 'menuitem'):
            nodes = scope.get_by_role(role, name=DOWNLOAD)
            for i in range(min(nodes.count(), 20)):
                if nodes.nth(i).is_visible():
                    return nodes.nth(i)
        return None

    def _new_images(self, baseline):
        found = []
        nodes = self.page.locator('main img, [role="main"] img')
        for i in range(nodes.count()):
            node = nodes.nth(i)
            if node.is_visible() and node.evaluate('''(e, before) => {
                    if (!e.complete || e.naturalWidth < 256 || e.naturalHeight < 256) return false;
                    if (e.closest('[data-message-author-role="user"],form,nav,aside,[contenteditable="true"]')) return false;
                    const src = e.currentSrc || e.src; return !!src && !before.includes(src); }''', baseline):
                found.append(node)
        return found

    # ----- one drawing -----------------------------------------------------------------------------
    def draw(self, brief, references=(), cancel=None, emit=lambda text: None):
        """Draw in a new ChatGPT conversation; returns [(name, png bytes, 'png')]."""
        from .attachments import image_kind
        self._start()
        if not self._signed_in():
            self._await_sign_in(cancel)
        p = self.page
        self._home()  # a new conversation, so nothing is ever sent into an old chat
        if not self._signed_in():
            self._await_sign_in(cancel)
        editor = self._editor()
        if editor is None:
            raise UserError('ChatGPT 网页的输入框没有出现，没有发送。')
        self._minimize()
        if p.locator('[data-message-author-role="assistant"]').count():
            raise UserError('没有进入空白的新对话，已停下，避免发到旧聊天里。')
        with tempfile.TemporaryDirectory(prefix='gptweb-') as tmp:
            if references:
                self.phase = '上传参考图'
                files = []
                for i, (name, raw, kind) in enumerate(references):
                    files.append(pathlib.Path(tmp) / f'reference-{i + 1}.{kind}')
                    files[-1].write_bytes(raw)
                inputs = p.locator('input[type="file"]')
                if not inputs.count():
                    raise UserError('ChatGPT 网页上找不到上传参考图的入口，没有发送。')
                inputs.first.set_input_files([str(f) for f in files])
                deadline = time.monotonic() + 60
                while p.locator('[role="progressbar"]').count() and time.monotonic() < deadline:
                    check(cancel)
                    p.wait_for_timeout(300)
            check(cancel)
            self.phase = '填写要求'
            editor.fill('请直接生成图片，不要只写方案。\n' + brief)
            deadline, button = time.monotonic() + 20, None
            while time.monotonic() < deadline:
                check(cancel)
                button = self._send_button(editor)
                if button is not None and button.is_enabled():
                    break
                p.wait_for_timeout(300)
            else:
                raise UserError('要求已经填好，但找不到发送按钮，没有发送。')
            self.phase = '发送'
            baseline = p.locator('img').evaluate_all('(nodes) => nodes.map(e => e.currentSrc || e.src)')
            try:
                button.click(timeout=10000)
            except Exception as exc:
                raise UserError('点了发送，但没能确认发出去；可能已经发出，不会再点第二次，请到 ChatGPT 网页看一下。') from exc
            self.phase = '等待出图'
            emit('ChatGPT 网页正在画…')
            started, stable, large, scope = time.monotonic(), 0, [], None
            while time.monotonic() - started < 900:
                check(cancel)
                scope = self._scope()
                large = []
                if scope is not None:
                    images = scope.locator('img')
                    large = [images.nth(i) for i in range(images.count()) if images.nth(i).is_visible()
                             and images.nth(i).evaluate('(e) => e.complete && e.naturalWidth >= 256 && e.naturalHeight >= 256')]
                if not large:
                    large = self._new_images(baseline)
                busy = has_visible(p.locator(STOP))
                stable = stable + 1 if large and not busy else 0
                if stable >= 4:
                    break
                if scope is not None and not large and not busy and time.monotonic() - started > 45:
                    text = scope.inner_text().strip()
                    if text and scope.get_by_role('button', name=re.compile('Copy|复制')).count():
                        raise UserError('ChatGPT 没有画图，它回复说：' + text[:300])
                p.wait_for_timeout(750)
            else:
                raise UserError('等了 15 分钟还没出图。没有重发，可以到 ChatGPT 网页看一下。')
            self.phase = '下载原图'
            large[0].hover()
            button = self._download_button(scope) if scope is not None else None
            if button is None:
                large[0].click()
                deadline = time.monotonic() + 15
                while button is None and time.monotonic() < deadline:
                    check(cancel)
                    button = self._download_button(p)
                    if button is None:
                        p.wait_for_timeout(300)
            if button is None:
                raise UserError('图画好了，但找不到原图的下载按钮；不会拿网页上的缩略图凑数。')
            with p.expect_download(timeout=30000) as info:
                button.click()
            target = pathlib.Path(tmp) / 'original.png'
            info.value.save_as(str(target))
            try:
                info.value.delete()
            except Exception:
                pass
            raw = target.read_bytes()
            kind = image_kind(raw)  # raises if it is not a real PNG/JPG
            p.keyboard.press('Escape')
            return [('chatgpt-1.' + kind, raw, kind)]


def sign_in_window():
    """An ordinary Edge window on Leswi's own ChatGPT profile, for signing in by hand (no automation)."""
    bridge().submit('close').result(timeout=30)
    profile().mkdir(parents=True, exist_ok=True)
    flags = {'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {}
    subprocess.Popen([str(browser()), '--user-data-dir=' + str(profile()), '--no-first-run', '--disable-sync', '--new-window',
                      'https://chatgpt.com/'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **flags)


_bridge, _lock = None, threading.Lock()


def bridge():
    global _bridge
    with _lock:
        if _bridge is None:
            _bridge = Bridge()
        return _bridge
