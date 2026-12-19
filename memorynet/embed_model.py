"""The memory-search weights the light installer leaves out (user decision 2026-12-13).

Qwen3-Embedding-0.6B-Q8_0.gguf, byte for byte the file the full installer carries: one commit on Hugging
Face, the size and SHA-256 measured on that official file. A fetch writes into the data folder (never the
program folder, so an upgrade cannot lose it), may resume a half file, is tried a few times, and only gets
its real name after the digest matches; anything else is thrown away rather than used. A copy the full
installer left in the program folder counts as present too, so that window offers no second 610 MB. Neither
the chat nor a search waits on it: without the weights search still matches keywords.

Prefer a verified copy in the data folder, then a verified bundled copy. Cache both matches and mismatches
in memory for an unchanged file. No result survives a restart, and read errors are never cached.

Where a failure came from decides which words it gets: a read from the line that timed out is the network's,
a write that failed is the disk's. Neither is ever reported as the other.

Each failure carries a short machine word as well as its sentence, so the window can say it in the user's
language instead of showing whatever language this file was written in.
"""
import errno
import hashlib
import os
import pathlib
import stat
import threading
import urllib.error
import urllib.request

from .paths import data_root

NAME = 'Qwen3-Embedding-0.6B-Q8_0.gguf'
BYTES = 639150592
SHA256 = '06507c7b42688469c4e7298b0a1e16deff06caf291cf0a5b278c308249c3e439'
COMMIT = '370f27d7550e0def9b39c1f16d3fbaa13aa67728'
# The official file first, then the mirror many people in mainland China can actually reach: the digest above
# is what makes the second no less trusted than the first (a mirror serving other bytes is refused, not kept).
URLS = (f'https://huggingface.co/Qwen/Qwen3-Embedding-0.6B-GGUF/resolve/{COMMIT}/{NAME}',
        f'https://hf-mirror.com/Qwen/Qwen3-Embedding-0.6B-GGUF/resolve/{COMMIT}/{NAME}')
COMPONENT = 'embed-v1'  # one folder per pinned file version, so a later change never overwrites one in use
# The errnos that mean this machine would not take the bytes (the window says "check free space and permissions").
# Looked up by name: a few do not exist on every system.
DISK_ERRORS = frozenset(getattr(errno, name) for name in
                        ('EACCES', 'EPERM', 'ENOSPC', 'EDQUOT', 'EROFS', 'EIO', 'ENAMETOOLONG') if hasattr(errno, name))


def _timed_out(exc):
    """A connection that opened and then never answered: raised straight by a waiting body, or wrapped by urllib
    (socket.timeout is this same TimeoutError class since 3.10)."""
    return isinstance(exc, TimeoutError) or (isinstance(exc, urllib.error.URLError)
                                             and isinstance(getattr(exc, 'reason', None), TimeoutError))


def _full(exc):
    """No room on this machine: waiting will not give it any (a scanner's grip or a folder that went may pass)."""
    return getattr(exc, 'errno', None) in (getattr(errno, 'ENOSPC', -1), getattr(errno, 'EDQUOT', -2))


def folder():
    """Where the weights belong in the data folder. Neither this nor target() makes the folder: a look at the
    state must not leave empty folders behind on a machine that never downloads anything."""
    return data_root() / 'components' / COMPONENT


def target():
    return folder() / NAME


_checks = {}
_check_lock = threading.Lock()


def _stamp(path):
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_size != BYTES:
        return None
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns, SHA256)


def _digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def usable(path, *, cached_only=False):
    """Only load the pinned bytes. Constructors and inventory may read the cache but never wait for disk I/O
    beyond stat. The background warmup, HTTP worker and lazy server launch share one verification."""
    path = pathlib.Path(path)
    try:
        stamp = _stamp(path)
        if not stamp:
            return False
        old, ok = _checks.get(path, (None, False))
        if old == stamp or cached_only:
            return old == stamp and ok
        with _check_lock:
            stamp = _stamp(path)
            if not stamp:
                return False
            old, ok = _checks.get(path, (None, False))
            if old != stamp:
                ok = _digest(path) == SHA256
                if _stamp(path) != stamp:  # replaced or rewritten while being read: retry on the next call
                    return False
                _checks[path] = (stamp, ok)
            return ok
    except OSError:
        return False


def choose(also=(), *, cached_only=False):
    """None means there is no verified copy; a download destination is not proof of readiness."""
    return next((pathlib.Path(p) for p in (target(), *also) if usable(p, cached_only=cached_only)), None)


def present(also=()):
    return choose(also) is not None


class _Corrupt(Exception):
    """The bytes are not the pinned file: this copy is dropped, never used."""

    def __init__(self, message, reason='digest'):
        super().__init__(message)
        self.reason = reason


class _Stopped(Exception):
    """The user closed the download."""


class _NoRoom(Exception):
    """This machine could not take the bytes: a full disk, a folder it may not write to. The line was fine, so
    retrying the same address would fail the same way; it is said as the disk's fault, never the network's."""

    def __init__(self, cause):
        super().__init__(str(cause))
        self.cause = cause


class Download:
    """One download for this program; the window reads `state()` while it works."""
    CHUNK = 1 << 20
    RETRIES = 3  # per source, so a dropped line can pick up where it stopped
    WAIT = (0.0, 5.0, 20.0)  # seconds before each attempt

    def __init__(self, urls=URLS, path=None, timeout=60, also=()):
        self.urls, self.target, self.timeout = tuple(urls), pathlib.Path(path or target()), timeout
        self.also = tuple(also)  # the program folder's copy, named by whoever knows where a full install puts it
        self.lock = threading.RLock()  # start/cancel answer with state() while they hold it
        self.thread = None
        self.stop = threading.Event()
        self.phase = 'idle'  # idle | working | failed | done
        self.done, self.total = 0, BYTES
        self.error, self.reason, self.detail = '', '', ''
        self.source = ''
        self.attempt = 0

    # ----- what the window asks ---------------------------------------------------------------
    def state(self):
        with self.lock:
            here = self._here()
            if self.phase == 'done' and not here:
                self.phase, self.done = 'idle', 0  # allow another repair in the same window
            total = self.total or BYTES
            return {'name': self.target.name, 'bytes': BYTES, 'present': here, 'phase': self.phase,
                    'done': self.done, 'total': total, 'error': self.error, 'reason': self.reason,
                    'detail': self.detail, 'source': self.source, 'attempt': self.attempt,
                    'percent': round(100 * self.done / total) if total else 0}

    def _here(self, *, cached_only=False):
        """The weights are here: the file this download would write, or a copy the caller told it about."""
        return any(usable(p, cached_only=cached_only) for p in (self.target, *self.also))

    def needs_check(self):
        """A cheap hint on the existing five-second heartbeat, never a hash or a wait on the download."""
        return not self._here(cached_only=True)

    def start(self):
        with self.lock:
            if self.phase == 'working':
                return self.state()
            if self._here():  # here already (a full install's copy counts): nothing to fetch
                self.phase, self.done, self.total = 'done', BYTES, BYTES
                self.error, self.reason, self.detail = '', '', ''
                return self.state()
            self.phase, self.done, self.error, self.reason, self.detail, self.attempt = 'working', 0, '', '', '', 0
        self.stop.clear()
        self.thread = threading.Thread(target=self._run, name='leswi-embed-download', daemon=True)
        self.thread.start()
        return self.state()

    def cancel(self):
        self.stop.set()
        with self.lock:
            if self.phase != 'working':
                return self._finish('idle', '已取消下载。', 'cancelled')
            return self.state()

    # ----- the fetch --------------------------------------------------------------------------
    def _run(self):
        part = self.target.with_name(self.target.name + '.part')
        try:
            self.target.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return self._finish('failed', f'没有地方放模型：{self.target.parent}（{exc}）', 'folder', str(exc))
        for url in self.urls:
            for attempt in range(self.RETRIES):
                if self.stop.is_set():
                    return self._finish('idle', '已取消下载。', 'cancelled')
                if attempt:
                    self.stop.wait(self.WAIT[min(attempt, len(self.WAIT) - 1)])
                    if self.stop.is_set():
                        return self._finish('idle', '已取消下载。', 'cancelled')
                with self.lock:
                    self.source, self.attempt = url, attempt + 1
                try:
                    self._fetch(url, part)
                    self._check(part)
                except _Stopped:
                    return self._finish('idle', '已取消下载。', 'cancelled')
                except _Corrupt as exc:
                    part.unlink(missing_ok=True)  # the half bytes of a wrong file are worth nothing
                    self._remember(str(exc), exc.reason)
                    continue
                except _NoRoom as exc:
                    # This machine, not the line, in the same words each time. No room cannot be waited out, so
                    # stop at once and never promise to carry on; anything else (a scanner holding the file, a
                    # folder that just went) keeps its tries. The bytes already written stay either way.
                    if _full(exc.cause):
                        return self._finish('failed', f'写不进磁盘：{exc}', 'disk', str(exc)[:200])
                    self._remember(f'写不进磁盘：{exc}', 'disk', str(exc)[:200])
                    continue
                except (urllib.error.URLError, OSError, ValueError) as exc:
                    if hasattr(exc, 'close'):
                        exc.close()  # an HTTPError holds the connection open otherwise
                    self._remember(*self._reason(exc))  # a partial file stays: the next try resumes it
                    continue
                try:
                    os.replace(part, self.target)
                except OSError as exc:
                    return self._finish('failed', f'模型下载好了，但放不进去：{self.target}（{exc}）', 'folder', str(exc))
                if not usable(self.target):  # the final path must also pass; prime the shared cache here
                    return self._finish('failed', '模型放好后未能通过校验，请重试。', 'failed')
                return self._finish('done', '')
        return self._finish('failed', self.error or '没有下载到模型，请稍后重试。', self.reason or 'failed', self.detail)

    def _fetch(self, url, part):
        have = part.stat().st_size if part.is_file() else 0
        if have > BYTES:  # something longer than the pinned file cannot be resumed
            part.unlink(missing_ok=True)
            have = 0
        self._progress(have)
        if have == BYTES:  # a whole file from an earlier turn: only the check is left
            return
        request = urllib.request.Request(url, headers={'User-Agent': 'Leswi', 'Accept': '*/*'})
        if have:
            request.add_header('Range', f'bytes={have}-')
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            if have and getattr(response, 'status', 200) != 206:  # this source ignored the range: start over
                have = 0
                self._progress(have)
            try:
                stream = part.open('ab' if have else 'wb')
            except OSError as exc:  # no folder, no permission: the disk's fault, said so
                raise _NoRoom(exc) from exc
            with stream:
                while True:
                    if self.stop.is_set():
                        raise _Stopped()
                    block = response.read(self.CHUNK)  # a read that fails here is the line's fault, not the disk's
                    if not block:
                        break
                    try:
                        stream.write(block)
                    except OSError as exc:
                        raise _NoRoom(exc) from exc
                    have += len(block)
                    self._progress(have)
                    if have > BYTES:
                        raise _Corrupt(f'下载到的文件比 {BYTES:,} 字节大，这一份不对。', 'size')
        if have != BYTES:
            raise ConnectionError(f'只下载到 {have:,} 字节，差 {BYTES - have:,} 字节。')

    def _check(self, part):
        size = part.stat().st_size
        if size != BYTES:
            raise _Corrupt(f'下载到 {size:,} 字节，应该是 {BYTES:,} 字节。', 'size')
        if _digest(part) != SHA256:
            raise _Corrupt('下载到的文件校验值不对，已经丢掉，不会拿去用。', 'digest')

    def _progress(self, done):
        with self.lock:
            self.done = done

    def _remember(self, error, reason='', detail=''):
        with self.lock:
            self.error, self.reason, self.detail = error, reason, detail

    def _finish(self, phase, error, reason='', detail=''):
        with self.lock:
            self.phase, self.error, self.reason, self.detail = phase, error, reason, detail
            if phase == 'done':
                self.done, self.total = BYTES, BYTES
        return self.state()

    @staticmethod
    def _reason(exc):
        """(sentence, machine word, detail) — the word is what the window shows in its own language. Where the
        failure happened decides it: a line that never answered is the network's, a write this machine refused is
        the disk's, and neither is told as the other (review 12-14: a read timeout used to send people to look at
        their free space)."""
        if isinstance(exc, urllib.error.HTTPError):
            return f'下载服务器回了 {exc.code}，稍后可以重试。', 'http', str(exc.code)
        if _timed_out(exc):  # the connection opened and then went quiet: what is here is still worth resuming
            return '下载超时了，已下载的部分会接着下。', 'timeout', str(exc)[:200]
        if isinstance(exc, urllib.error.URLError):  # refused, no route, a name that will not resolve
            return f'连不上下载服务器（{exc.reason}），请检查网络后重试。', 'network', str(exc.reason)
        if isinstance(exc, ConnectionError):  # a dropped line: the file on disk is worth resuming
            return f'下载中断（{exc}），已下载的部分会接着下。', 'stopped', str(exc)[:200]
        if isinstance(exc, OSError) and getattr(exc, 'errno', None) in DISK_ERRORS:
            return f'写不进磁盘：{exc}', 'disk', str(exc)[:200]
        return f'下载没有完成：{exc}', 'failed', str(exc)[:200]
