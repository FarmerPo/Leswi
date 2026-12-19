"""Offline QR for a short HTTPS IPv4 URL. Version 2-L, byte mode, mask 0, one RS block."""
import itertools


def _codewords(url):
    data = url.encode('ascii')
    if len(data) > 32:
        raise ValueError('手机连接地址太长。')
    bits = '0100' + f'{len(data):08b}' + ''.join(f'{b:08b}' for b in data) + '0000'
    words = [int(bits[i:i + 8], 2) for i in range(0, len(bits), 8)]
    words.extend(itertools.islice(itertools.cycle([236, 17]), 34 - len(words)))

    def multiply(a, b):
        result = 0
        while b:
            if b & 1:
                result ^= a
            b >>= 1
            a = (a << 1) ^ (0x11d if a & 128 else 0)
        return result

    divisor = [1]
    root = 1
    for _ in range(10):
        divisor = [x ^ multiply(y, root) for x, y in zip(divisor + [0], [0] + divisor)]
        root = multiply(root, 2)
    rem = [0] * 10
    for b in words:
        lead = b ^ rem[0]
        rem = [x ^ multiply(y, lead) for x, y in zip(rem[1:] + [0], divisor[1:])]
    return words + rem


def matrix(url):
    grid = [[None] * 25 for _ in range(25)]
    for i in range(25):
        grid[i][6] = grid[6][i] = i % 2 == 0
    for x, y, radius in ((3, 3, 4), (21, 3, 4), (3, 21, 4), (18, 18, 2)):
        for j in range(max(0, y - radius), min(25, y + radius + 1)):
            for i in range(max(0, x - radius), min(25, x + radius + 1)):
                distance = max(abs(i - x), abs(j - y))
                grid[j][i] = distance not in (2, 4) if radius == 4 else distance != 1
    for i in range(15):
        bit = bool((0x77c4 >> i) & 1)
        if i < 8:
            grid[i if i < 6 else i + 1][8] = grid[8][24 - i] = bit
        else:
            grid[8][7 if i == 8 else 14 - i] = grid[10 + i][8] = bit
    grid[17][8] = True
    bits = iter(''.join(f'{b:08b}' for b in _codewords(url)) + '0000000')
    for n, right in enumerate((24, 22, 20, 18, 16, 14, 12, 10, 8, 5, 3, 1)):
        for y in (range(25) if n % 2 else reversed(range(25))):
            for x in (right, right - 1):
                if grid[y][x] is None:
                    grid[y][x] = (next(bits) == '1') ^ ((x + y) % 2 == 0)
    return [''.join('1' if bit else '0' for bit in row) for row in grid]
