"""Time spent awake, with sparse sleep checkpoints for saved task durations."""
import ctypes
import os
import time


if os.name == 'nt':
    _kernel = ctypes.WinDLL('api-ms-win-core-realtime-l1-1-1')
    _awake = _kernel.QueryUnbiasedInterruptTimePrecise
    _uptime = _kernel.QueryInterruptTimePrecise
    for _timer in (_awake, _uptime):
        _timer.argtypes = (ctypes.POINTER(ctypes.c_ulonglong),)
        _timer.restype = None


def _seconds(timer):
    ticks = ctypes.c_ulonglong()
    timer(ctypes.byref(ticks))
    return ticks.value / 10_000_000


def awake_now():
    return _seconds(_awake) if os.name == 'nt' else time.monotonic()


def sleep_seconds():
    return _seconds(_uptime) - _seconds(_awake) if os.name == 'nt' else 0.0


# The calls are sampled separately and can be briefly descheduled.
MIN_SLEEP = 0.25


def mark(checkpoints, at):
    slept = sleep_seconds()
    if not checkpoints or (at >= checkpoints[-1][0] and slept - checkpoints[-1][1] > MIN_SLEEP):
        return [*checkpoints, (at, slept)]
    return checkpoints


def _offset(checkpoints, at):
    return next((value for stamp, value in reversed(checkpoints) if stamp <= at), checkpoints[0][1])


def elapsed(start, end, checkpoints=(), queues=()):
    slept = _offset(checkpoints, end) - _offset(checkpoints, start) if checkpoints else 0
    # Deduct only the awake part of each wait that overlaps this stage.
    seconds = end - start - slept
    for a, b in queues:
        if a < end and b > start:
            seconds -= elapsed(max(start, a), min(end, b), checkpoints)
    return max(0, seconds)
