"""Independent, read-only-source chat media extraction (not wired into import).

No process scan, key cache, network, automatic analysis or bundled decoder.
Callers supply database/media keys and a source resolver with proven message links.
Database keys and image keys are separate inputs; missing links never use time guesses.
Only media from selected conversations should be passed here. Every filesystem
operation requires explicit authorized roots and a caller-owned scratch directory.

PARTIAL IMPLEMENTATION: automatic key discovery and WXGF rendering are not
implemented. WXGF originals are archived; native joins are supplied separately.
HashMediaResolver accepts explicit PersistStore originals by exact message MD5.
Without a message hash or a verified native join, cache paths are not evidence.
chat_media_qq supplies account-scoped QQ message-element joins with MD5+size
checks. chat_media_native supplies WeChat VoiceInfo; chat_media_wechat joins
image-resource/hardlink snapshots. None discovers keys or imports data; real-data
revalidation is separate.
"""
from contextlib import closing, contextmanager
import ctypes
from dataclasses import dataclass, field
import hashlib
import io
import os
from pathlib import Path
import re
import sqlite3
import struct
import subprocess
import tempfile
import time
import wave
import xml.etree.ElementTree as ET

from . import chat_direct, chat_qq, media_image
from .media_process import CodecProcess
from .paths import app_home


class MediaError(ValueError):
    """Stable, non-sensitive error code (never include a source path or key)."""


@dataclass(frozen=True)
class MediaRef:
    platform: str
    account_id: str
    chat_id: str
    message_id: str
    sender_id: str
    timestamp: int
    kind: str
    source_db: str
    source_table: str
    sequence: int = 0
    element_index: int = 0
    content_md5: str = ''
    server_id: str = ''

    def __post_init__(self):
        if self.platform not in {'wechat', 'qq'} or self.kind not in {'image', 'sticker', 'voice'}:
            raise MediaError('invalid_kind')
        if any(not isinstance(v, str) or not v for v in (
                self.account_id, self.chat_id, self.message_id, self.sender_id, self.source_db, self.source_table)):
            raise MediaError('missing_message_identity')
        if any(type(v) is not int or v < 0 for v in (self.timestamp, self.sequence, self.element_index)):
            raise MediaError('invalid_message_order')
        if self.content_md5 and not re.fullmatch('[0-9a-fA-F]{32}', self.content_md5):
            raise MediaError('invalid_content_hash')
        object.__setattr__(self, 'content_md5', self.content_md5.lower())

    @property
    def identity(self):
        return (self.platform, self.account_id, self.chat_id, self.source_db,
                self.source_table, self.message_id, self.element_index)


@dataclass(frozen=True)
class MediaSource:
    """One exact original supplied by a resource-index resolver; never a thumbnail.

    `data` can be a SILK BLOB read from a media DB. File paths require allowed_roots.
    AES and XOR keys are intentionally excluded from repr and from every manifest.
    """
    path: Path | None = None
    data: bytes | None = field(default=None, repr=False)
    image_key: bytes | None = field(default=None, repr=False)
    xor_key: int | None = field(default=None, repr=False)
    original: bool = True
    message_identity: tuple | None = None


def _jpeg_main_end(data):
    """Walk main-image markers, not EOI bytes inside APP/EXIF thumbnails.

    This is bounded structural framing, NOT full JPEG decoding. Opaque segments
    are skipped by length; entropy byte stuffing, restart markers and multiple
    scans are handled. Bytes after the main EOI intentionally remain untouched.
    """
    if not data.startswith(b'\xff\xd8\xff'):
        return False
    at, entropy, frame, scan = 2, False, False, False
    while at < len(data):
        if entropy:
            at = data.find(b'\xff', at)
            if at < 0:
                return False
        if data[at] != 0xff:
            return False
        while at < len(data) and data[at] == 0xff:
            at += 1
        if at >= len(data):
            return False
        marker, at = data[at], at + 1
        if marker == 0x00 or 0xd0 <= marker <= 0xd7:
            if not entropy:
                return False
            continue
        if marker == 0xd9:
            return frame and scan
        if marker == 0x01:  # TEM is standalone; no length field.
            continue
        if marker < 0xc0 or marker == 0xd8 or at + 2 > len(data):
            return False
        size = int.from_bytes(data[at:at + 2], 'big')
        if size < 2 or at + size > len(data):
            return False
        if marker in {0xc0, 0xc1, 0xc2, 0xc3, 0xc5, 0xc6, 0xc7,
                      0xc9, 0xca, 0xcb, 0xcd, 0xce, 0xcf}:
            frame = True
        if marker == 0xda:
            if not frame:
                return False
            scan = True
        entropy = marker == 0xda or (entropy and marker == 0xdc)  # DNL can interrupt a scan.
        at += size
    return False


def image_format(data):
    if data.startswith(b'\x89PNG\r\n\x1a\n') and data.endswith(b'IEND\xaeB`\x82'):
        return 'png'
    if _jpeg_main_end(data):
        return 'jpg'
    if data[:6] in (b'GIF87a', b'GIF89a') and data.endswith(b';'):
        return 'gif'
    if len(data) >= 12 and data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        if struct.unpack_from('<I', data, 4)[0] + 8 == len(data):
            return 'webp'
    if data[:4].lower() == b'wxgf':
        return 'wxgf'
    return ''


def _ecb_decrypt(data, key):
    """Windows CNG AES ECB, using the project's existing key-handle lifetime helper."""
    if len(key) != 16 or not data or len(data) % 16:
        raise MediaError('invalid_image_key_or_block')
    aes = chat_direct._Aes(key)
    try:
        mode = ctypes.create_unicode_buffer('ChainingModeECB')
        aes._check(aes._dll.BCryptSetProperty(aes._key, ctypes.c_wchar_p('ChainingMode'),
                                             mode, ctypes.sizeof(mode), 0))
        source = ctypes.create_string_buffer(data, len(data))
        target = ctypes.create_string_buffer(len(data))
        done = ctypes.c_ulong()
        aes._check(aes._dll.BCryptDecrypt(aes._key, source, len(data), None, None, 0,
                                         target, len(data), ctypes.byref(done), 0))
        return target.raw[:done.value]
    finally:
        aes.close()


def decode_dat(data, *, image_key=None, xor_key=None, aes_decrypt=None):
    """Return (original bytes, extension): plain, old XOR, V1 or V2 .dat.

    V1/V2 layout: 6-byte signature, two LE uint32 lengths, reserved byte,
    PKCS7 AES-128-ECB prefix, untouched middle and single-byte XOR tail.
    Unknown containers (including a literal V4 signature) fail explicitly.
    No assumption that a SQLCipher key is an image key.
    """
    if not isinstance(data, bytes) or not data:
        raise MediaError('empty_media')
    if fmt := image_format(data):
        return data, fmt
    if data.startswith(b'\x07\x08'):
        if data[:6] not in (b'\x07\x08V1\x08\x07', b'\x07\x08V2\x08\x07'):
            raise MediaError('unsupported_dat_container')
        if len(data) < 15:
            raise MediaError('truncated_dat')
        prefix_len, tail_len = struct.unpack_from('<II', data, 6)
        block_len = (prefix_len // 16 + 1) * 16
        if 15 + block_len + tail_len > len(data):
            raise MediaError('truncated_dat')
        key = b'cfcd208495d565ef' if data[3:4] == b'1' else image_key
        if key is None:
            raise MediaError('image_key_required')
        if not isinstance(key, bytes) or len(key) != 16:
            raise MediaError('invalid_image_key_or_block')
        try:
            head = (aes_decrypt or _ecb_decrypt)(data[15:15 + block_len], key)
        except (OSError, ValueError):
            raise MediaError('image_decrypt_failed') from None
        padding = head[-1] if head else 0
        if not 1 <= padding <= 16 or head[-padding:] != bytes([padding]) * padding:
            raise MediaError('invalid_image_padding')
        head = head[:-padding]
        if len(head) != prefix_len:
            raise MediaError('invalid_image_length')
        split = len(data) - tail_len
        middle, tail = data[15 + block_len:split], data[split:]
        if tail_len and xor_key is None:
            # Only a consistent known JPEG trailer is accepted, not a guessed default.
            if head.startswith(b'\xff\xd8\xff') and tail_len >= 2:
                candidate = tail[-2] ^ 0xff
                if tail[-1] ^ candidate == 0xd9:
                    xor_key = candidate
            if xor_key is None:
                raise MediaError('image_xor_key_required')
        if xor_key is not None and (type(xor_key) is not int or not 0 <= xor_key <= 255):
            raise MediaError('invalid_xor_key')
        plain = head + middle + bytes(b ^ (xor_key or 0) for b in tail)
        if fmt := image_format(plain):
            return plain, fmt
        raise MediaError('invalid_image')
    for magic in (b'\x89PNG\r\n\x1a\n', b'\xff\xd8\xff', b'GIF87a', b'GIF89a', b'RIFF', b'wxgf'):
        key = data[0] ^ magic[0]
        if len(data) >= len(magic) and bytes(b ^ key for b in data[:len(magic)]) == magic:
            plain = bytes(b ^ key for b in data)
            if fmt := image_format(plain):
                return plain, fmt
    raise MediaError('unsupported_or_corrupt_image')


def _silk_packets(data):
    """Validate packet framing before passing user media to a native decoder."""
    if not isinstance(data, bytes) or not data.startswith((b'#!SILK_V3', b'\x02#!SILK_V3')):
        raise MediaError('unsupported_voice')
    if len(data) > 16 << 20:
        raise MediaError('voice_decoder_limit')
    at, count = (10 if data.startswith(b'\x02') else 9), 0
    while at < len(data):
        if at + 2 > len(data):
            raise MediaError('invalid_silk_packets')
        size = struct.unpack_from('<h', data, at)[0]
        at += 2
        if size == -1 and at == len(data):
            break
        if not 0 < size <= 5120 or at + size > len(data):
            raise MediaError('invalid_silk_packets')
        at += size
        count += 1
    if not count:
        raise MediaError('truncated_silk')
    return count


def _run_sdk(args, *, cwd, stdout, stderr, shell, timeout, creationflags,
             max_pcm_bytes, max_log_bytes):
    """Terminate an over-budget decoder while it is running, not after timeout.

    The job enforces memory, CPU and a one-process limit before any codec code
    executes. This disk watchdog is still not an OS filesystem quota: one polling
    interval can overshoot. The explicitly installed executable is trusted.
    """
    process = CodecProcess(args, cwd=cwd, stdout=stdout, stderr=stderr,
                           shell=shell, creationflags=creationflags,
                           cpu_seconds=min(120, max(1, int(timeout))))
    deadline = time.monotonic() + timeout
    try:
        while process.poll() is None:
            for name, limit in (('output.pcm', max_pcm_bytes), ('decoder.log', max_log_bytes)):
                path = cwd / name
                if path.is_symlink() or path.exists() and path.stat().st_size > limit:
                    raise MediaError('voice_decoder_limit')
            if time.monotonic() >= deadline:
                raise MediaError('voice_decode_timeout')
            time.sleep(0.01)
        return process.returncode
    finally:
        try:
            if process.poll() is None:
                process.kill()
            process.wait()
        finally:
            process.close()


@dataclass(frozen=True)
class SdkSilkDecoder:
    """Explicitly installed SDK executable; per-call intermediates always cleaned.

    Distribution still requires both kn007 MIT and Skype SDK notices. No binary
    is downloaded or bundled here. scratch_root must be a caller-owned directory.
    """
    executable: Path
    scratch_root: Path
    timeout: int = 30
    max_pcm_bytes: int = 64 << 20

    def __call__(self, data, sample_rate):
        _silk_packets(data)
        if len(data) > 16 << 20 or sample_rate not in (8000, 12000, 16000, 24000, 48000):
            raise MediaError('voice_decoder_limit')
        try:
            exe = Path(self.executable).resolve(strict=True)
            root = _private_root(self.scratch_root)
            if (not exe.is_file() or not 0 < self.timeout <= 120
                    or type(self.max_pcm_bytes) is not int or not 0 < self.max_pcm_bytes <= 64 << 20):
                raise MediaError('invalid_decoder_configuration')
            with tempfile.TemporaryDirectory(prefix='silk-', dir=root) as work_name:
                work = Path(work_name)
                (work / 'input.silk').write_bytes(data)
                with (work / 'decoder.log').open('wb') as log:
                    code = _run_sdk([str(exe), 'input.silk', 'output.pcm', '-Fs_API', str(sample_rate), '-quiet'],
                                    cwd=work, stdout=log, stderr=log, shell=False,
                                    timeout=self.timeout, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
                                    max_pcm_bytes=self.max_pcm_bytes, max_log_bytes=1 << 20)
                log_path, pcm_path = work / 'decoder.log', work / 'output.pcm'
                if code or log_path.stat().st_size > 1 << 20:
                    raise MediaError('voice_decode_failed')
                log_data = log_path.read_bytes().lower()
                if b'error' in log_data or b'returned' in log_data:
                    raise MediaError('voice_decode_failed')
                if (not pcm_path.is_file() or pcm_path.is_symlink()
                        or not 0 < pcm_path.stat().st_size <= self.max_pcm_bytes):
                    raise MediaError('invalid_pcm')
                with pcm_path.open('rb') as handle:
                    pcm = handle.read(self.max_pcm_bytes + 1)
                if not pcm or len(pcm) % 2 or len(pcm) > self.max_pcm_bytes:
                    raise MediaError('invalid_pcm')
                return pcm
        except (OSError, subprocess.SubprocessError):
            raise MediaError('voice_decode_failed') from None


def installed_silk_decoder():
    """Use the locally deployed, reviewed SDK executable at a fixed path."""
    folder = app_home() / 'decoders'
    exe = folder / 'silk_v3_decoder.exe'
    if os.name == 'nt' and folder.resolve() == folder and not exe.is_symlink() and exe.is_file():
        return SdkSilkDecoder(exe, folder)


def silk_to_wav(data, decoder, *, sample_rate=24000, max_pcm_bytes=64 << 20):
    """decoder(silk_bytes, sample_rate) -> signed 16-bit little-endian mono PCM.

    Decoder is deliberately injected: no pilk or unreviewed binary ships here.
    It must reject malformed packets; a SILK header alone is not successful decoding.
    """
    if not isinstance(data, bytes) or not data.startswith((b'#!SILK_V3', b'\x02#!SILK_V3')):
        raise MediaError('unsupported_voice')
    if len(data) <= (10 if data.startswith(b'\x02') else 9):
        raise MediaError('truncated_silk')
    _silk_packets(data)
    if len(data) > 16 << 20:
        raise MediaError('voice_decoder_limit')
    if type(max_pcm_bytes) is not int or not 0 < max_pcm_bytes <= 64 << 20:
        raise MediaError('invalid_pcm_limit')
    if decoder is None:
        raise MediaError('decoder_required')
    if sample_rate not in (8000, 12000, 16000, 24000, 48000):
        raise MediaError('invalid_sample_rate')
    try:
        pcm = decoder(data, sample_rate)
    except Exception:
        raise MediaError('voice_decode_failed') from None
    if not isinstance(pcm, bytes) or not pcm or len(pcm) % 2 or len(pcm) > max_pcm_bytes:
        raise MediaError('invalid_pcm')
    out = io.BytesIO()
    with wave.open(out, 'wb') as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(pcm)
    return out.getvalue()


def select_media(refs):
    """Metadata-only preview: all images/voices and ten candidate stickers per chat.

    This preview cannot establish availability. extract_media checks originals
    BEFORE selecting its ten usable stickers, and can backfill unavailable entries.
    Both senders count. Missing hashes in this preview are not falsely deduplicated.
    """
    refs = _ordered_refs(refs, 100000)
    selected, seen, counts = [], {}, {}
    for ref in refs:
        if ref.kind != 'sticker':
            selected.append(ref)
            continue
        scope = (ref.platform, ref.account_id, ref.chat_id)
        hashes = seen.setdefault(scope, set())
        content = ref.content_md5 or ref.identity
        if content in hashes:
            continue
        hashes.add(content)
        if counts.get(scope, 0) < 10:
            counts[scope] = counts.get(scope, 0) + 1
            selected.append(ref)
    return selected


def _private_root(root):
    try:
        path = Path(root).absolute()
        if path.resolve(strict=True) != path or not path.is_dir():
            raise MediaError('private_scratch_required')
        return path
    except (OSError, ValueError, TypeError):
        raise MediaError('private_scratch_required') from None


def _roots(roots):
    try:
        return tuple(Path(p).resolve(strict=True) for p in roots)
    except (OSError, ValueError, TypeError):
        raise MediaError('invalid_allowed_roots') from None


def _opened_path(handle):
    """Resolve the object actually opened, including a Windows junction swap."""
    if os.name == 'nt':
        import msvcrt
        dll = ctypes.WinDLL('kernel32', use_last_error=True)
        final_path = dll.GetFinalPathNameByHandleW
        final_path.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_ulong, ctypes.c_ulong]
        final_path.restype = ctypes.c_ulong
        buffer = ctypes.create_unicode_buffer(32768)
        length = final_path(msvcrt.get_osfhandle(handle.fileno()), buffer, len(buffer), 0)
        if not length or length >= len(buffer):
            raise MediaError('source_handle_unresolved')
        value = buffer.value
        if value.startswith('\\\\?\\UNC\\'):
            value = '\\\\' + value[8:]
        elif value.startswith('\\\\?\\'):
            value = value[4:]
        return Path(value)
    fd = Path('/proc/self/fd') / str(handle.fileno())
    if fd.exists():
        return fd.resolve(strict=True)
    raise MediaError('source_handle_unresolved')


@contextmanager
def _checked_open(path, roots):
    # Only missing components may remain unresolved; permissive resolution can
    # swallow access errors on Windows and cannot establish the path's scope.
    try:
        path = Path(path).resolve(strict=os.path.ALLOW_MISSING)
    except (OSError, RuntimeError):
        raise MediaError('source_path_unresolved') from None
    if not any(path.is_relative_to(root) for root in roots):
        raise MediaError('source_outside_allowed_roots')
    # Recheck after strict resolution and again against the opened handle.
    try:
        path = path.resolve(strict=True)
        if not any(path.is_relative_to(root) for root in roots):
            raise MediaError('source_outside_allowed_roots')
        if not path.is_file():
            raise MediaError('source_not_file')
        with path.open('rb') as handle:
            actual = _opened_path(handle)
            if not any(actual.is_relative_to(root) for root in roots):
                raise MediaError('source_outside_allowed_roots')
            import stat
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise MediaError('source_not_file')
            yield handle, actual
    except OSError:
        raise MediaError('source_read_failed') from None


def _source_bytes(source, roots, max_bytes):
    if not isinstance(source, MediaSource) or not source.original:
        raise MediaError('original_required')
    if (source.path is None) == (source.data is None):
        raise MediaError('ambiguous_source')
    if source.data is not None:
        if not isinstance(source.data, bytes) or len(source.data) > max_bytes:
            raise MediaError('media_too_large_or_invalid')
        return source.data
    with _checked_open(source.path, roots) as (handle, path):
        if any(p.lower() in {'thumb', 'thumbnail'} for p in path.parts) or path.stem.lower().endswith('_t'):
            raise MediaError('thumbnail_not_allowed')
        if os.fstat(handle.fileno()).st_size > max_bytes:
            raise MediaError('media_too_large_or_invalid')
        data = handle.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise MediaError('media_too_large_or_invalid')
    return data


def _store(folder, data, extension, budget):
    digest = hashlib.sha256(data).hexdigest()
    target = folder / (digest + '.' + extension)
    if target.is_symlink():
        raise MediaError('output_conflict')
    if target.exists():
        with _checked_open(target, (folder,)) as (handle, _):
            if os.fstat(handle.fileno()).st_size != len(data):
                raise MediaError('output_conflict')
            check, remaining = hashlib.sha256(), len(data)
            while remaining:
                chunk = handle.read(min(1 << 20, remaining))
                if not chunk:
                    raise MediaError('output_conflict')
                remaining -= len(chunk)
                check.update(chunk)
            if handle.read(1) or check.hexdigest() != digest:
                raise MediaError('output_conflict')
        return target.name, digest
    if len(data) > budget[0] or len(budget) > 1 and not budget[1]:
        raise MediaError('output_budget_exceeded')
    # Never expose a partial final file or replace an existing path.
    partial = None
    try:
        with tempfile.NamedTemporaryFile(prefix='.part-', dir=folder, delete=False) as handle:
            partial = Path(handle.name)
            handle.write(data)
        # Close (including a failed write/flush) BEFORE Windows cleanup or commit.
        os.link(partial, target)
    except BaseException as exc:
        if partial is not None:
            try:
                partial.unlink(missing_ok=True)
            except OSError:
                # Keep the original write/interrupt/commit error, not a cleanup error.
                exc.add_note('media_partial_cleanup_failed')
        raise
    else:
        partial.unlink(missing_ok=True)
    budget[0] -= len(data)
    if len(budget) > 1:
        budget[1] -= 1
    return target.name, digest


def _ordered_refs(refs, max_refs):
    out, identities = [], set()
    for ref in refs:
        if len(out) >= max_refs:
            raise MediaError('too_many_media_refs')
        if not isinstance(ref, MediaRef):
            raise MediaError('invalid_media_ref')
        if ref.identity in identities:
            raise MediaError('duplicate_message_element')
        identities.add(ref.identity)
        out.append(ref)
    return sorted(out, key=lambda r: (r.timestamp, r.sequence, r.identity), reverse=True)


def extract_media(refs, resolver, output_dir, *, scratch_root=None, allowed_roots=(), decoder=None,
                  max_bytes=32 << 20, max_total_bytes=512 << 20, max_refs=100000,
                  originals_only=False, max_files=200000):
    """Archive in a NEW direct child of an explicitly supplied private scratch root.

    Recent stickers are chosen from successfully usable, content-verified originals,
    not from missing cache entries. Failed rows remain auditable but consume no slot.
    WXGF/SILK originals have stored=True even when conversion is unavailable.
    The source resolver is trusted; a supplied message_identity is checked exactly.
    No persistent memory or sticker library is modified here.
    """
    if (type(max_bytes) is not int or not 0 < max_bytes <= 128 << 20
            or type(max_total_bytes) is not int or not 0 < max_total_bytes <= 2 << 30
            or type(max_refs) is not int or not 0 < max_refs <= 100000):
        raise MediaError('invalid_media_limit')
    selected = _ordered_refs(refs, max_refs)
    roots = _roots(allowed_roots)
    root = _private_root(scratch_root)
    folder = Path(output_dir).absolute()
    if folder.parent != root:
        raise MediaError('output_outside_private_scratch')
    folder.mkdir(parents=False, exist_ok=False)
    manifest, sticker_hashes, budget = [], {}, [max_total_bytes, max_files]
    for ref in selected:
        scope = (ref.platform, ref.account_id, ref.chat_id)
        seen = sticker_hashes.setdefault(scope, set())
        if not originals_only and ref.kind == 'sticker' and len(seen) >= 10:
            continue
        row = {k: getattr(ref, k) for k in (
            'platform', 'account_id', 'chat_id', 'message_id', 'sender_id', 'timestamp',
            'kind', 'source_db', 'source_table', 'sequence', 'element_index', 'server_id')}
        row.update(media_id=hashlib.sha256(repr(ref.identity).encode()).hexdigest(),
                   recent_sticker=False, status='missing_source', stored=False,
                   original_file='', wav_file='', sha256='', format='')
        try:
            try:
                source = resolver(ref)
            except MediaError:
                raise
            except Exception:
                raise MediaError('source_resolve_failed') from None
            if source is None:
                manifest.append(row)
                continue
            if not isinstance(source, MediaSource):
                raise MediaError('original_required')
            if source.message_identity is not None and source.message_identity != ref.identity:
                raise MediaError('source_message_mismatch')
            data = _source_bytes(source, roots, max_bytes)
            if ref.kind == 'voice':
                if not data.startswith((b'#!SILK_V3', b'\x02#!SILK_V3')):
                    raise MediaError('unsupported_voice')
                fmt = 'silk'
            else:
                data, fmt = decode_dat(data, image_key=source.image_key, xor_key=source.xor_key)
            if ref.content_md5 and hashlib.md5(data).hexdigest() != ref.content_md5:
                raise MediaError('source_hash_mismatch')
            digest = hashlib.sha256(data).hexdigest()
            if not originals_only and ref.kind == 'sticker' and digest in seen:
                continue
            if fmt not in {'silk', 'wxgf'}:
                try:
                    media_image.validate_image(data, scratch_root=root)
                except media_image.ImageError as exc:
                    if str(exc) == 'image_decoder_unavailable':
                        # Preserve an original that cannot be checked on this host,
                        # but never let it count as a usable recent sticker.
                        row['original_file'], row['sha256'] = _store(folder, data, fmt, budget)
                        row.update(format=fmt, stored=True)
                        raise MediaError('stored_image_decoder_unavailable') from None
                    raise MediaError(str(exc)) from None
            row['original_file'], row['sha256'] = _store(folder, data, fmt, budget)
            row.update(format=fmt, stored=True)
            if fmt == 'silk':
                if originals_only:
                    raise MediaError('decoder_required')
                wav = silk_to_wav(data, decoder)
                row['wav_file'], _ = _store(folder, wav, 'wav', budget)
            elif fmt == 'wxgf':
                raise MediaError('stored_unsupported_format')
            row['status'] = 'ready'
            if ref.kind == 'sticker':
                seen.add(digest)
                row['recent_sticker'] = True
        except MediaError as exc:
            row['status'] = str(exc)
        except Exception:
            row['status'] = 'source_read_or_resolve_failed'
        manifest.append(row)
    return manifest


class HashMediaResolver:
    """Index explicitly supplied originals (including PersistStore candidates).

    Only exact decoded-byte MD5 joins to a message hash are allowed. Filenames,
    timestamps and directory order are never evidence. No native DB schema is
    inferred. Native resource-DB joins must be supplied by a separate adapter.
    """
    def __init__(self, sources, *, allowed_roots=(), max_bytes=32 << 20,
                 max_sources=10000, max_total_bytes=512 << 20):
        if (type(max_sources) is not int or not 0 < max_sources <= 100000
                or type(max_bytes) is not int or not 0 < max_bytes <= 128 << 20
                or type(max_total_bytes) is not int or not 0 < max_total_bytes <= 2 << 30):
            raise MediaError('invalid_media_limit')
        self._sources, self.issues = {}, []
        roots, total = _roots(allowed_roots), 0
        for index, source in enumerate(sources):
            if index >= max_sources:
                raise MediaError('too_many_media_sources')
            try:
                raw = _source_bytes(source, roots, max_bytes)
            except MediaError as exc:
                # A disappearing/unreadable cache entry is not an index-wide failure.
                # Boundary violations, malformed inputs and limits MUST still abort.
                if str(exc) not in {'source_read_failed', 'source_not_file'}:
                    raise
                self.issues.append({'source_index': index, 'status': str(exc)})
                continue
            total += len(raw)
            if total > max_total_bytes:
                raise MediaError('source_budget_exceeded')
            try:
                plain, _ = decode_dat(raw, image_key=source.image_key, xor_key=source.xor_key)
            except MediaError as exc:
                self.issues.append({'source_index': index, 'status': str(exc)})
                continue
            digest = hashlib.md5(plain).hexdigest()
            self._sources.setdefault(digest, source)

    def __call__(self, ref):
        return self._sources.get(ref.content_md5) if ref.kind in {'image', 'sticker'} else None


def _copy_bounded(source, target, roots, limit):
    with _checked_open(source, roots) as (handle, _):
        before = os.fstat(handle.fileno())
        if before.st_size > limit:
            raise MediaError('database_limit')
        with target.open('xb') as out:
            total = 0
            while chunk := handle.read(min(1 << 20, limit - total + 1)):
                total += len(chunk)
                if total > limit:
                    raise MediaError('database_limit')
                out.write(chunk)
        after = os.fstat(handle.fileno())
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise MediaError('database_changed_during_copy')
        return (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)


def decrypt_database(platform, source, target, key, *, scratch_root=None,
                     allowed_roots=(), max_database_bytes=256 << 20, max_wal_bytes=64 << 20):
    """Bounded encrypted snapshot -> private partial plaintext -> no-replace commit.

    Keys are supplied in memory only. Existing app-wide SQLCipher readers remain
    unchanged; their whole-file allocations are capped here before invoking them.
    All encrypted snapshots and failed plaintext outputs are removed on every exit.
    """
    if platform not in {'wechat', 'qq'}:
        raise MediaError('invalid_platform')
    if (type(max_database_bytes) is not int or not 0 < max_database_bytes <= 256 << 20
            or type(max_wal_bytes) is not int or not 0 < max_wal_bytes <= 64 << 20):
        raise MediaError('invalid_database_limit')
    root, roots = _private_root(scratch_root), _roots(allowed_roots)
    target, source = Path(target).absolute(), Path(source)
    if target.parent != root:
        raise MediaError('output_outside_private_scratch')
    if target.exists() or target.is_symlink():
        raise MediaError('fresh_database_target_required')
    try:
        with tempfile.TemporaryDirectory(prefix='media-db-', dir=root) as work_name:
            work = Path(work_name)
            snapshot, plain = work / 'encrypted.db', work / 'plain.db'
            stamps = {}
            for suffix, limit in (('', max_database_bytes), ('-wal', max_wal_bytes), ('-shm', 1 << 20)):
                path = Path(str(source) + suffix)
                if suffix and not path.exists():
                    stamps[path] = None
                    continue
                stamps[path] = _copy_bounded(path, Path(str(snapshot) + suffix), roots, limit)
            for path, stamp in stamps.items():
                if stamp is None:
                    if path.exists():
                        raise MediaError('database_changed_during_copy')
                else:
                    now = path.stat()
                    if (now.st_dev, now.st_ino, now.st_size, now.st_mtime_ns) != stamp:
                        raise MediaError('database_changed_during_copy')
            # Reject a tiny forged WAL advertising an enormous plaintext output.
            wal = Path(str(snapshot) + '-wal')
            shm = Path(str(snapshot) + '-shm')
            _, pages = chat_direct._wal_frames(wal.read_bytes() if wal.exists() else b'',
                                               'invalid_database_log', shm.read_bytes() if shm.exists() else b'')
            if pages and pages * chat_direct.PAGE > max_database_bytes:
                raise MediaError('database_limit')
            module = chat_qq if platform == 'qq' else chat_direct
            first = module.first_page(snapshot) if platform == 'qq' else module._first_page(snapshot)
            if not module.key_fits(key, first):
                raise MediaError('database_key_mismatch')
            module.decrypt(snapshot, plain, key)
            if not plain.is_file() or plain.stat().st_size > max_database_bytes:
                raise MediaError('database_limit')
            os.link(plain, target)
        return target
    except MediaError:
        raise
    except Exception:
        raise MediaError('database_decrypt_failed') from None


@contextmanager
def _readonly(path, *, allowed_roots=(), scratch_root=None, max_database_bytes=256 << 20):
    # SQLite only reopens our own private copy, never an untrusted source path.
    if type(max_database_bytes) is not int or not 0 < max_database_bytes <= 256 << 20:
        raise MediaError('invalid_database_limit')
    root, roots = _private_root(scratch_root), _roots(allowed_roots)
    wal = Path(str(path) + '-wal')
    if wal.exists():
        with _checked_open(wal, roots) as (handle, _):
            if os.fstat(handle.fileno()).st_size:
                raise MediaError('plaintext_snapshot_requires_checkpoint')
    with tempfile.TemporaryDirectory(prefix='media-read-', dir=root) as folder:
        snapshot = Path(folder) / 'snapshot.db'
        _copy_bounded(path, snapshot, roots, max_database_bytes)
        if wal.exists() and wal.stat().st_size:
            raise MediaError('database_changed_during_copy')
        try:
            with closing(sqlite3.connect(snapshot.as_uri() + '?mode=ro&immutable=1', uri=True)) as db:
                yield db
        except sqlite3.DatabaseError:
            raise MediaError('database_read_failed') from None


def _columns(db, table):
    return {r[1] for r in db.execute('PRAGMA table_info("' + table.replace('"', '""') + '")')}


def _fields(data):
    """Strict protobuf wire reader; reject truncated or unsupported payloads."""
    def varint(at):
        value = 0
        for shift in range(0, 70, 7):
            if at >= len(data):
                raise MediaError('invalid_media_elements')
            byte = data[at]
            at += 1
            if shift == 63 and byte > 1:
                raise MediaError('invalid_media_elements')
            value |= (byte & 127) << shift
            if byte < 128:
                return value, at
        raise MediaError('invalid_media_elements')
    at = 0
    while at < len(data):
        tag, at = varint(at)
        if not tag >> 3:
            raise MediaError('invalid_media_elements')
        wire = tag & 7
        if wire == 0:
            value, at = varint(at)
        elif wire in (1, 2, 5):
            size, at = varint(at) if wire == 2 else (8 if wire == 1 else 4, at)
            if at + size > len(data):
                raise MediaError('invalid_media_elements')
            value, at = data[at:at + size], at + size
        else:
            raise MediaError('invalid_media_elements')
        yield tag >> 3, value


class MediaScan(list):
    """List-compatible scan results with receipts even when no issues list is passed."""
    def __init__(self, issues=None):
        super().__init__()
        self.issues = issues if issues is not None else []


def _issue(issues, platform, database, table, ident, code):
    if issues is not None:
        issues.append(dict(platform=platform, source_db=Path(database).name,
                           source_table=table, message_id=str(ident), status=code))


def _scan_limits(max_metadata_bytes, max_records):
    if (type(max_metadata_bytes) is not int or not 0 < max_metadata_bytes <= 1 << 20
            or type(max_records) is not int or not 0 < max_records <= 100000):
        raise MediaError('invalid_scan_limit')


def qq_media_refs(plain_database, account_id, selected, *, allowed_roots=(), scratch_root=None, issues=None,
                  max_metadata_bytes=1 << 20, max_records=100000):
    """Scan selected messages, isolating bad records with optional issue receipts.

    Kind metadata alone is never an original locator; chat_media_qq rechecks the
    selected message elements. Large BLOBs are rejected before materialization.
    """
    _scan_limits(max_metadata_bytes, max_records)
    selected = set(selected)
    if len(selected) > 1000:
        raise MediaError('too_many_selected_chats')
    out, records = MediaScan(issues), 0
    issues = out.issues
    if not selected:
        return out
    with _readonly(plain_database, allowed_roots=allowed_roots, scratch_root=scratch_root) as db:
        for table, group in (('c2c_msg_table', False), ('group_msg_table', True)):
            peers = [p[6:] if group else p for p in selected if p.startswith('group:') == group]
            if not peers:
                continue
            columns = _columns(db, table)
            if not {'40001', '40003', '40020', '40021', '40050', '40800'} <= columns:
                raise MediaError('unsupported_qq_media_schema')
            slots = ','.join('?' for _ in peers)
            direction = '"40013"' if group and '40013' in columns else 'NULL'
            query = (f'SELECT "40001", "40003", "40020", "40021", "40050", '
                     f'CASE WHEN length("40800") <= ? THEN "40800" END, {direction} '
                     f'FROM "{table}" WHERE "40021" IN ({slots})')
            for ident, seq, sender, peer, stamp, data, sent in db.execute(query, [max_metadata_bytes, *peers]):
                records += 1
                if records > max_records:
                    raise MediaError('too_many_media_records')
                if sent == 3:
                    continue
                try:
                    if not sender or ident is None or not isinstance(data, bytes):
                        raise MediaError('invalid_or_large_qq_record')
                    pending, index = [], 0
                    for number, value in _fields(data):
                        if number != 40800 or not isinstance(value, bytes):
                            continue
                        if index >= 4096:
                            raise MediaError('too_many_media_elements')
                        item = dict(_fields(value))
                        kind = item.get(45002)
                        media = ('sticker' if kind in (6, 11) or kind == 2 and item.get(45003) == 1
                                 else 'image' if kind == 2 else 'voice' if kind == 4 else '')
                        if media:
                            pending.append(MediaRef('qq', account_id, ('group:' if group else '') + str(peer),
                                                    str(ident), str(sender), int(stamp or 0), media,
                                                    Path(plain_database).name, table, int(seq or 0), index))
                        index += 1
                    if len(out) + len(pending) > max_records:
                        raise MediaError('too_many_media_refs')
                    out.extend(pending)
                except (MediaError, ValueError, TypeError, OverflowError) as exc:
                    if isinstance(exc, MediaError) and str(exc) == 'too_many_media_refs':
                        raise
                    _issue(issues, 'qq', plain_database, table, ident, 'invalid_qq_media_record')
    return out


def _metadata_text(content, compressed, limit):
    if isinstance(content, bytes):
        if compressed or content[:4] == b'\x28\xb5\x2f\xfd':
            from compression import zstd
            try:
                decoder = zstd.ZstdDecompressor(options={zstd.DecompressionParameter.window_log_max: 23})
                content = decoder.decompress(content, max_length=limit + 1)
                if len(content) > limit or not decoder.eof or decoder.unused_data:
                    raise MediaError('invalid_or_large_wechat_metadata')
            except zstd.ZstdError:
                raise MediaError('invalid_or_large_wechat_metadata') from None
        return content.decode('utf-8', 'replace')
    if not isinstance(content, str) or len(content.encode('utf-8')) > limit:
        raise MediaError('invalid_or_large_wechat_metadata')
    return content


def _xml_md5(text, kind):
    if '<' not in text:
        return ''
    if '<!DOCTYPE' in text.upper() or '<!ENTITY' in text.upper():
        raise MediaError('invalid_media_xml')
    try:
        xml = ET.fromstring(text[text.index('<'):])
    except ET.ParseError:
        raise MediaError('invalid_media_xml') from None
    wanted = 'emoji' if kind == 47 else 'img'
    for node in xml.iter():
        if node.tag.rsplit('}', 1)[-1] == wanted:
            value = node.get('md5', '')
            if re.fullmatch('[0-9a-fA-F]{32}', value):
                return value.lower()
    return ''


def wechat_media_refs(plain_shard, account_id, selected, *, allowed_roots=(), scratch_root=None, issues=None,
                      max_metadata_bytes=1 << 20, max_records=100000):
    """Preserve shard/table/local ID/server ID; never pair media by timestamps."""
    _scan_limits(max_metadata_bytes, max_records)
    out, records = MediaScan(issues), 0
    issues = out.issues
    selected = set(selected)
    if len(selected) > 1000:
        raise MediaError('too_many_selected_chats')
    if not selected:
        return out
    with _readonly(plain_shard, allowed_roots=allowed_roots, scratch_root=scratch_root) as db:
        if 'user_name' not in _columns(db, 'Name2Id'):
            raise MediaError('unsupported_wechat_media_schema')
        names = {}
        for ident, name in db.execute('SELECT rowid, CASE WHEN length(user_name) <= 2048 '
                                      'THEN user_name END FROM Name2Id LIMIT ?', (max_records + 1,)):
            if len(names) >= max_records:
                raise MediaError('too_many_wechat_senders')
            names[ident] = name
        for peer in dict.fromkeys(selected):
            table = chat_direct._table(peer)
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
                continue
            columns = _columns(db, table)
            required = {'local_id', 'local_type', 'real_sender_id', 'create_time', 'sort_seq',
                        'message_content', 'WCDB_CT_message_content'}
            if not required <= columns:
                raise MediaError('unsupported_wechat_media_schema')
            server = 'server_id' if 'server_id' in columns else 'NULL'
            query = (f'SELECT local_id, {server}, local_type, real_sender_id, create_time, '
                      'sort_seq, CASE WHEN length(CAST(message_content AS BLOB)) <= ? THEN message_content END, '
                     f'WCDB_CT_message_content FROM "{table}" '
                      'WHERE (local_type & 4294967295) IN (3,34,47)')
            for ident, sid, kind, sender, stamp, seq, content, compressed in db.execute(query, (max_metadata_bytes,)):
                records += 1
                if records > max_records:
                    raise MediaError('too_many_media_records')
                try:
                    account = names.get(sender)
                    if not account:
                        raise MediaError('unresolved_wechat_sender')
                    if ident is None:
                        raise MediaError('missing_message_identity')
                    base = kind & 0xffffffff
                    digest = ''
                    if base in (3, 47):
                        text = _metadata_text(content, compressed == 4, max_metadata_bytes)
                        digest = _xml_md5(text, base)
                    out.append(MediaRef('wechat', account_id, peer, str(ident), account, int(stamp or 0),
                                        {3: 'image', 34: 'voice', 47: 'sticker'}[base],
                                        Path(plain_shard).name, table, int(seq or 0), 0, digest,
                                        str(sid) if sid else ''))
                except (MediaError, ValueError, TypeError, OverflowError):
                    _issue(issues, 'wechat', plain_shard, table, ident, 'invalid_wechat_media_record')
    return out
