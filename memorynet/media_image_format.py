"""Strict PNG/GIF framing in addition to permissive system pixel decoders.

No rendering or model analysis. Enforce complete compressed streams, CRCs and
animation framing, because WIC may successfully recover pixels from corrupt data.
"""
import struct
import zlib


class StructureError(ValueError):
    pass


def _bad(code='image_decode_failed'):
    raise StructureError(code)


def check(data):
    if data.startswith(b'\x89PNG\r\n\x1a\n'):
        _png(data)
    elif data[:6] in (b'GIF87a', b'GIF89a'):
        _gif(data)
    elif data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        # Do not silently validate only the still preview of an animation.
        at = 12
        if len(data) < 12 or struct.unpack_from('<I', data, 4)[0] + 8 != len(data):
            _bad()
        while at < len(data):
            if at + 8 > len(data):
                _bad()
            kind, size = data[at:at + 4], struct.unpack_from('<I', data, at + 4)[0]
            if size > len(data) - at - 8:
                _bad()
            if kind in {b'ANIM', b'ANMF'} or kind == b'VP8X' and size and data[at + 8] & 2:
                _bad('image_decoder_unavailable')
            at += 8 + size + (size & 1)
        if at != len(data):
            _bad()


def _png(data):
    at, header, ended, idat_end = 8, None, False, False
    compressed, seen_data = [], False
    while at < len(data):
        if len(data) - at < 12:
            _bad()
        size = struct.unpack_from('>I', data, at)[0]
        kind = data[at + 4:at + 8]
        if (not all(65 <= c <= 90 or 97 <= c <= 122 for c in kind)
                or not 65 <= kind[2] <= 90
                or kind[0] < 97 and kind not in {b'IHDR', b'PLTE', b'IDAT', b'IEND'}):
            _bad()
        if size > len(data) - at - 12:
            _bad()
        chunk = memoryview(data)[at + 8:at + 8 + size]
        crc = zlib.crc32(chunk, zlib.crc32(kind))
        if crc != struct.unpack_from('>I', data, at + 8 + size)[0]:
            _bad()
        if header is None and kind != b'IHDR':
            _bad()
        if kind in {b'acTL', b'fcTL', b'fdAT'}:
            # WIC's built-in PNG decoder doesn't validate APNG frames. Keep the
            # original but do not call that animation usable after only one frame.
            _bad('image_decoder_unavailable')
        if kind == b'IHDR':
            if header is not None or size != 13:
                _bad()
            header = struct.unpack('>IIBBBBB', chunk)
        elif kind == b'IDAT':
            if idat_end:
                _bad()
            compressed.append(chunk)
            seen_data = True
        elif kind == b'IEND':
            if size or not seen_data:
                _bad()
            ended = True
            at += size + 12
            break
        elif seen_data:
            idat_end = True
        at += size + 12
    if not ended or at != len(data) or header is None:
        _bad()
    width, height, depth, color, compression, filtering, interlace = header
    depths = {0: {1, 2, 4, 8, 16}, 2: {8, 16}, 3: {1, 2, 4, 8}, 4: {8, 16}, 6: {8, 16}}
    if (color not in depths or depth not in depths[color] or compression or filtering or interlace not in {0, 1}):
        _bad()
    if not 0 < width * height <= 32_000_000:
        _bad('image_decode_limit')
    bits = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[color] * depth
    passes = [(0, 0, 1, 1)] if not interlace else [(0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8),
                                                (2, 0, 4, 4), (0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2)]
    lengths = []
    for x, y, dx, dy in passes:
        w, h = max(0, (width - x + dx - 1) // dx), max(0, (height - y + dy - 1) // dy)
        if w and h:
            lengths.append((((w * bits + 7) // 8) + 1, h))
    expected = sum(size * rows for size, rows in lengths)
    stream = zlib.decompressobj()
    total, pass_index, row_at, rows_left = 0, 0, 0, lengths[0][1]
    for source in compressed:
        # Never allocate the whole expanded image just to validate it.
        pending = source
        while pending:
            try:
                plain = stream.decompress(pending, min(65536, expected - total + 1))
            except zlib.error:
                _bad()
            pending = stream.unconsumed_tail
            if stream.unused_data or total + len(plain) > expected:
                _bad()
            pos = 0
            while pos < len(plain):
                if pass_index >= len(lengths):
                    _bad()
                if row_at == 0 and plain[pos] > 4:
                    _bad()
                size = lengths[pass_index][0]
                step = min(len(plain) - pos, size - row_at)
                row_at += step
                pos += step
                if row_at == size:
                    row_at = 0
                    rows_left -= 1
                    if not rows_left:
                        pass_index += 1
                        if pass_index < len(lengths):
                            rows_left = lengths[pass_index][1]
            total += len(plain)
    if not stream.eof or stream.unused_data or total != expected or row_at:
        _bad()


def _gif(data):
    if len(data) < 13:
        _bad()
    width, height, packed = struct.unpack_from('<HHB', data, 6)
    if not 0 < width * height <= 32_000_000:
        _bad('image_decode_limit')
    palette = 2 << (packed & 7) if packed & 128 else 0
    at = 13 + 3 * palette
    count = total = 0

    def blocks():
        nonlocal at
        parts = []
        while at < len(data):
            n = data[at]
            at += 1
            if not n:
                return b''.join(parts)
            if at + n > len(data):
                _bad()
            parts.append(data[at:at + n])
            at += n
        _bad()

    while at < len(data):
        tag = data[at]
        at += 1
        if tag == 0x3b:
            if at != len(data) or not count:
                _bad()
            return
        if tag == 0x21:
            if at >= len(data):
                _bad()
            at += 1  # Extension label; all extension payloads use sub-blocks.
            blocks()
            continue
        if tag != 0x2c or at + 9 > len(data):
            _bad()
        x, y, w, h, flags = struct.unpack_from('<HHHHB', data, at)
        at += 9
        total += w * h
        count += 1
        if count > 256 or total > 64_000_000 or w * h > 32_000_000:
            _bad('image_decode_limit')
        if not w or not h or x + w > width or y + h > height:
            _bad()
        colors = palette
        if flags & 128:
            colors = 2 << (flags & 7)
            at += 3 * colors
        if not colors or at >= len(data):
            _bad()
        size = data[at]
        at += 1
        _gif_lzw(blocks(), size, w * h, colors)
    _bad()


def _gif_lzw(data, minimum, expected, colors):
    if not 2 <= minimum <= 8:
        _bad()
    clear, at, total, previous = 1 << minimum, 0, 0, None
    table, bits, next_code = {}, minimum + 1, 0
    first = True
    while at + bits <= len(data) * 8:
        value = int.from_bytes(data[at // 8:at // 8 + 3], 'little') >> (at % 8)
        code = value & ((1 << bits) - 1)
        at += bits
        if first and code != clear:
            _bad()
        first = False
        if code == clear:
            table = {i: bytes([i]) for i in range(clear)}
            bits, next_code, previous = minimum + 1, clear + 2, None
            continue
        if code == clear + 1:
            if total != expected:
                _bad()
            return
        entry = table.get(code)
        if entry is None:
            if code != next_code or previous is None:
                _bad()
            entry = previous + previous[:1]
        total += len(entry)
        if total > expected or any(c >= colors for c in entry):
            _bad()
        if previous is not None and next_code < 4096:
            table[next_code] = previous + entry[:1]
            next_code += 1
            if next_code == (1 << bits) and bits < 12:
                bits += 1
        previous = entry
    _bad()
