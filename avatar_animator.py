"""Animate status line avatars in terminals that only draw static Kitty images.

One process serves every session. The status line describes the avatar on screen
in a small state file; this process replaces that image's pixels frame by frame.
It exits as soon as no session has been busy for a while.
"""
import base64
import fcntl
import json
import os
from pathlib import Path
import sys
import time

LOCK_NAME = 'avatar.lock'
PREFIX = 'avatar-'
MIN_INTERVAL = .28
SCAN_SECONDS = 1.0
TAIL_SECONDS = 120   # keep moving this long after the last busy refresh
STALE_SECONDS = 30   # the status line stopped refreshing: its client is gone
LINGER_SECONDS = 5   # avoid restarting between two short bursts of work
WRITE_SECONDS = 1.0
CACHE_LIMIT = 24


def frame_payload(image_id, png, layers, columns, rows):
    """Upload one PNG plus its virtual placement, reusing the image ID."""
    def apc(control, data=b''):
        sequence = b'\x1b_G' + control.encode() + (b';' + data if data else b'') + b'\x1b\\'
        for _ in range(int(layers)):
            sequence = b'\x1bPtmux;' + sequence.replace(b'\x1b', b'\x1b\x1b') + b'\x1b\\'
        return sequence

    data = base64.standard_b64encode(png)
    chunks = [data[i:i + 4096] for i in range(0, len(data), 4096)]
    out = b''
    for n, chunk in enumerate(chunks):
        more = int(n < len(chunks) - 1)
        out += apc(f'a=t,f=100,i={image_id},q=2,m={more}' if n == 0 else f'm={more},q=2', chunk)
    return out + apc(f'a=p,U=1,i={image_id},c={columns},r={rows},q=2')


def running(directory):
    """True while an animator holds the lock."""
    try:
        fd = os.open(Path(directory) / LOCK_NAME, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        return True  # nowhere to coordinate: never spawn blindly
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return False
    except OSError:
        return True
    finally:
        os.close(fd)


def spawn(directory):
    import subprocess
    subprocess.Popen([sys.executable, os.path.abspath(__file__), str(directory)],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True, cwd='/')


class _Stalled(Exception):
    pass


def write_tty(path, payload, timeout=WRITE_SECONDS):
    """Write one image as a single uninterruptible write.

    The agent CLI draws on the same terminal. A non-blocking or sliced write can
    stop halfway through an escape sequence when the terminal is busy; the CLI's
    next output then cuts the sequence and the remaining base64 shows up as text.
    The kernel holds the terminal's write lock for the whole of a blocking write,
    so nothing can land inside it. The timer only covers a terminal that hangs.
    Returns None, writing nothing, when the terminal is backed up: the CLI may be
    halfway through its own output then.
    """
    import select
    import signal

    def stalled(*_):
        raise _Stalled

    try:
        fd = os.open(path, os.O_WRONLY | os.O_NOCTTY | os.O_NONBLOCK)
    except OSError:
        return False
    previous = None
    sent = 0
    try:
        if not select.select([], [fd], [], timeout)[1]:
            return None
        previous = signal.signal(signal.SIGALRM, stalled)
        os.set_blocking(fd, True)
        signal.setitimer(signal.ITIMER_REAL, max(timeout, WRITE_SECONDS))
        sent = os.write(fd, payload)
        signal.setitimer(signal.ITIMER_REAL, 0)
    except (OSError, _Stalled):
        pass
    finally:
        if previous is not None:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, previous)
        if previous is not None and sent < len(payload):
            try:
                os.set_blocking(fd, False)
                os.write(fd, b'\x1b\\')  # close the sequence so later output survives
            except OSError:
                pass
        os.close(fd)
    return sent == len(payload)


def alive(pid):
    if not pid:
        return True
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


class Avatar:
    def __init__(self):
        self.stamp = None
        self.state = {}
        self.busy_at = 0.0
        self.index = 0
        self.due = 0.0
        self.failed = False

    def load(self, path, stamp):
        if stamp == self.stamp:
            return
        state = json.loads(path.read_text(encoding='utf-8'))
        if state.get('image_id') != self.state.get('image_id'):
            self.index, self.due = 0, 0.0
        self.stamp, self.state, self.failed = stamp, state, False
        if state.get('busy'):
            self.busy_at = stamp

    def active(self, now):
        return (not self.failed and len(self.state.get('frames') or ()) > 1
                and now - self.stamp < STALE_SECONDS and now - self.busy_at < TAIL_SECONDS
                and alive(self.state.get('owner')))


class Animator:
    def __init__(self, directory, write=write_tty):
        self.directory, self.write = Path(directory), write
        self.avatars, self.payloads = {}, {}

    def scan(self, now):
        found = set()
        for path in self.directory.glob(PREFIX + '*.json'):
            try:
                stamp = path.stat().st_mtime
                if now - stamp > 86400:
                    path.unlink()
                    continue
                if now - stamp > STALE_SECONDS:
                    continue
                self.avatars.setdefault(path.name, Avatar()).load(path, stamp)
                found.add(path.name)
            except (OSError, ValueError):
                continue
        for name in set(self.avatars) - found:
            del self.avatars[name]

    def payload(self, state, index):
        key = (state['frames'][index], state['image_id'], state['layers'])
        if key not in self.payloads:
            while len(self.payloads) >= CACHE_LIMIT * 8:
                self.payloads.pop(next(iter(self.payloads)))
            self.payloads[key] = frame_payload(state['image_id'], Path(key[0]).read_bytes(),
                                               state['layers'], *state['cells'])
        return self.payloads[key]

    def step(self, now):
        """Draw every due frame; return when the next one is due, or None when idle."""
        upcoming = None
        for avatar in self.avatars.values():
            if not avatar.active(now):
                continue
            state = avatar.state
            if now >= avatar.due:
                avatar.index = (avatar.index + 1) % len(state['frames'])
                try:
                    avatar.failed = self.write(state['tty'], self.payload(state, avatar.index), 0) is False
                except (OSError, KeyError, TypeError):
                    avatar.failed = True
                if avatar.failed:
                    continue
                avatar.due = now + max(MIN_INTERVAL, state.get('interval') or 0)
            upcoming = avatar.due if upcoming is None else min(upcoming, avatar.due)
        return upcoming


def main():
    directory = Path(sys.argv[1])
    lock = os.open(directory / LOCK_NAME, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return
    source = Path(__file__)
    version = source.stat().st_mtime
    animator = Animator(directory)
    last_active, next_scan = time.time(), 0.0
    while True:
        now = time.time()
        if now >= next_scan:
            try:
                if source.stat().st_mtime != version:
                    return  # updated: the next refresh starts the new code
            except OSError:
                return
            animator.scan(now)
            next_scan = now + SCAN_SECONDS
        upcoming = animator.step(now)
        if upcoming is not None:
            last_active = now
        elif now - last_active > LINGER_SECONDS:
            return
        wake = next_scan if upcoming is None else min(upcoming, next_scan)
        time.sleep(max(.02, wake - time.time()))


if __name__ == '__main__':
    main()
