"""Terminal detection and positioned graphics for the shared agent theme."""
import base64
import json
import os
from pathlib import Path
import re
import sys
import time
import unicodedata

from lazy_modules import LazyModule

subprocess = LazyModule('subprocess')


def tmux(*args, socket=None):
    try:
        cmd = ['tmux', *(['-S', socket] if socket else []), *args]
        return subprocess.run(cmd, capture_output=True, text=True, timeout=.6).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ''


def terminal_kind():
    explicit = os.environ.get('AGENT_THEME_TERMINAL', '').lower()
    if explicit:
        return explicit
    name = os.environ.get('TERM_PROGRAM', '').lower()
    if os.environ.get('TMUX'):
        pane = os.environ.get('TMUX_PANE', '')
        version = tmux('display-message', '-p', '-t', pane, '#{client_termtype}').lower()
        for kind in ('ghostty', 'rex', 'wezterm', 'iterm2', 'kitty'):
            if version.startswith(kind):
                return 'iterm.app' if kind == 'iterm2' else kind
        pid = tmux('display-message', '-p', '-t', pane, '#{client_pid}')
        try:
            env = Path(f'/proc/{pid}/environ').read_bytes().split(b'\0')
            if any(e.startswith(b'WT_SESSION=') for e in env):
                return 'windowsterminal'
        except OSError:
            pass
        session = tmux('display-message', '-p', '-t', pane, '#{session_id}')
        saved = tmux('show-environment', '-t', session, 'TERM_PROGRAM')
        if saved.startswith('TERM_PROGRAM='):
            name = saved.partition('=')[2].lower()
    if os.environ.get('WT_SESSION'):
        return 'windowsterminal'
    if name:
        return 'iterm.app' if name == 'iterm2' else name
    term = os.environ.get('TERM', '').lower()
    if os.environ.get('REX_BLOCK') or os.environ.get('REX_SESSION'):
        return 'rex'
    if os.environ.get('GHOSTTY_RESOURCES_DIR') or term == 'xterm-ghostty':
        return 'ghostty'
    if os.environ.get('KITTY_WINDOW_ID') or term == 'xterm-kitty':
        return 'kitty'
    if os.environ.get('LC_TERMINAL', '').lower() == 'iterm2' or os.environ.get('ITERM_SESSION_ID'):
        return 'iterm.app'
    if os.environ.get('WEZTERM_PANE'):
        return 'wezterm'
    return ''


def terminal_version(env=None):
    source = os.environ if env is None else env
    return (source.get('AGENT_THEME_TERM_VERSION')
            or source.get('TERM_PROGRAM_VERSION')
            or source.get('LC_TERMINAL_VERSION')
            or '')


def wrap(payload, layers=1):
    for _ in range(layers):
        payload = b'\x1bPtmux;' + payload.replace(b'\x1b', b'\x1b\x1b') + b'\x1b\\'
    return payload


def supports_kitty_cells(version):
    name = version.lower().strip()
    if re.match(r'(?:rex|kitty|ghostty)(?:\s|$)', name):
        return True
    match = re.match(r'(?:iterm2|iterm\.app)\s+(\d+)\.(\d+)\.(\d+)', name)
    return bool(match and tuple(map(int, match.groups())) >= (3, 7, 3))


def client_supports_kitty(client_termtype, env=None, allow_env_fallback=False):
    if client_termtype and client_termtype.strip():
        return supports_kitty_cells(client_termtype)
    if not allow_env_fallback:
        return False
    source = os.environ if env is None else env
    kind = (source.get('AGENT_THEME_TERMINAL') or '').lower()
    if kind in ('rex', 'kitty', 'ghostty'):
        return True
    if kind in ('iterm.app', 'iterm2'):
        return supports_kitty_cells('iterm2 ' + terminal_version(source))
    return False


def client_needs_frame_cycling(client_termtype, env=None, allow_env_fallback=False):
    """True for Kitty-placeholder terminals that ignore a=f/a=a animations (e.g. Rex)."""
    name = (client_termtype or '').lower().strip()
    if name:
        return bool(re.match(r'rex(?:\s|$)', name))
    if not allow_env_fallback:
        return False
    source = os.environ if env is None else env
    return (source.get('AGENT_THEME_TERMINAL') or '').lower() == 'rex'


CLIENT_FORMAT = ('#{client_pid}|#{client_created}|#{client_termtype}|'
                 '#{client_termfeatures}|#{client_flags}|#{client_activity}')


def pane_clients(pane, socket=None):
    """(visible, active clients) of a pane from a single tmux process."""
    if not pane:
        return False, ()
    head, _, listing = tmux('display-message', '-p', '-t', pane,
                            '#{window_active}|#{window_zoomed_flag}|#{pane_active}|#{session_attached}',
                            ';', 'list-clients', '-t', pane, '-F', CLIENT_FORMAT,
                            socket=socket).partition('\n')
    parts = head.split('|')
    visible = (len(parts) == 4 and parts[0] == '1' and parts[3].isdigit() and int(parts[3]) > 0
               and (parts[1] != '1' or parts[2] == '1'))
    if not visible:
        return False, ()
    return True, tuple((c[0], c[1], c[2]) for c in select_active_clients(parse_clients(listing)))


def pane_visibility_and_session(pane, socket=None):
    value = tmux('display-message', '-p', '-t', pane,
                 '#{window_active}|#{window_zoomed_flag}|#{pane_active}|#{session_attached}|#{session_id}',
                 socket=socket)
    parts = value.split('|')
    if len(parts) != 5:
        return False, ''
    visible = (parts[0] == '1' and parts[3].isdigit() and int(parts[3]) > 0
               and (parts[1] != '1' or parts[2] == '1'))
    return visible, parts[4]


ACTIVE_CLIENT_WINDOW = 5


def parse_clients(raw):
    """Parse tmux list-clients rows into (pid, created, termtype, features, flags, activity)."""
    records = []
    for line in raw.splitlines():
        parts = line.split('|', 5)
        if len(parts) == 6:
            pid, created, termtype, features, flags, act = parts
            activity = int(act) if act.isdigit() else 0
            records.append((pid, created, termtype, features, flags, activity))
        elif len(parts) == 4:
            pid, created, termtype, features = parts
            records.append((pid, created, termtype, features, '', 0))
        elif len(parts) == 3:
            pid, created, termtype = parts
            records.append((pid, created, termtype, '', '', 0))
    return tuple(sorted(records))


def select_active_clients(records):
    """Narrow mixed multi-client sessions to the client(s) currently in use.

    An idle background client (such as an unfocused Windows Terminal window
    left attached to a WSL tmux session while the user works in Rex) must not
    downgrade the active terminal's graphics to ANSI.
    """
    if len(records) <= 1:
        return tuple(records)
    latest = max(r[5] for r in records)
    recent = [r for r in records if latest - r[5] <= ACTIVE_CLIENT_WINDOW]
    if len(recent) == 1:
        return tuple(recent)
    focused = [r for r in recent if 'focused' in r[4].split(',')]
    if focused and len(focused) < len(recent):
        return tuple(focused)
    return tuple(recent)


def attached_clients(pane='', socket=None, session=''):
    if not session and pane:
        session = tmux('display-message', '-p', '-t', pane, '#{session_id}', socket=socket)
        if not session:
            return ()
    args = ['list-clients', *(['-t', session] if session else []), '-F', CLIENT_FORMAT]
    active = select_active_clients(parse_clients(tmux(*args, socket=socket)))
    return tuple((c[0], c[1], c[2]) for c in active)


def cell_size(socket=None, pane='', terminal='windowsterminal'):
    """Use the outer image client's font metrics, not stale nested-tmux metrics."""
    session = tmux('display-message','-p','-t',pane,'#{session_id}',socket=socket) if pane else ''
    args = ['list-clients', *(['-t',session] if session else []), '-F',
            '#{client_cell_width}|#{client_cell_height}|#{client_termtype}|#{client_activity}']
    candidates = []
    for line in tmux(*args,socket=socket).splitlines():
        parts = line.split('|')
        if len(parts)!=4:
            continue
        try:
            w,h,activity = int(parts[0]),int(parts[1]),int(parts[3])
        except ValueError:
            continue
        if not (0<w<100 and 0<h<150):
            continue
        name = parts[2].lower()
        match = not name or 'windows' in name if terminal=='windowsterminal' else terminal in name
        candidates.append((match,activity,w,h))
    if candidates:
        _,_,w,h = max(candidates)
        return w,h
    try:
        import fcntl,struct,termios
        rows,cols,x,y = struct.unpack('HHHH',fcntl.ioctl(sys.stdout.fileno(),termios.TIOCGWINSZ,b'\0'*8))
        if rows and cols and x and y:
            return max(1,x//cols),max(1,y//rows)
    except (OSError,ValueError):
        pass
    return 10,20


def position(payload, row, col, layers=1, clear=False, sync=False):
    prefix = (b'\x1b[?2026h' if sync else b'') + b'\x1b7'
    if clear:
        # Erase the previous frame with the terminal's current default background.
        # Send this through passthrough too: identical tmux cells may not repaint.
        prefix += b'\x1b[0m'
        for y in range(row,row+5):
            prefix += f'\x1b[{y};{col}H'.encode() + b' '*10
    suffix = b'\x1b8' + (b'\x1b[?2026l' if sync else b'')
    return wrap(prefix + f'\x1b[{row};{col}H'.encode() + payload + suffix, layers)


_FRAME_CACHE = {}


def frame_at(folder, now):
    key = str(folder)
    cached = _FRAME_CACHE.get(key)
    if cached is None:
        frames = [p for p in sorted(folder.glob('*.png')) if not p.name.startswith('.')]
        if not frames:
            return None
        try:
            gaps = json.loads((folder/'meta.json').read_text())['gaps']
            if len(gaps) != len(frames) or not all(g > 0 for g in gaps):
                raise ValueError('invalid gaps')
        except (OSError, ValueError, KeyError, TypeError):
            gaps = [120] * len(frames)
        cached = (frames, gaps, sum(gaps))
        _FRAME_CACHE[key] = cached
    frames, gaps, total = cached
    if not frames:
        return None
    tick = (now * 1000) % total
    for frame, gap in zip(frames, gaps):
        if tick < gap:
            return frame
        tick -= gap
    return frames[-1]


def inline_png(png):
    raw = png.read_bytes()
    return (f'\x1b]1337;File=inline=1;width=10;height=5;preserveAspectRatio=1;'
            f'doNotMoveCursor=1;size={len(raw)}:').encode() + base64.b64encode(raw) + b'\x07'


def draw_sixel_later(png, offset, size, marker):
    """Draw after Claude has printed its status line; ANSI remains as fallback."""
    pane = os.environ.get('TMUX_PANE')
    if not pane or not png.with_suffix('.six').is_file():
        return
    sys.stdout.flush()
    if os.fork():
        return
    try:
        os.setsid()
        null = os.open(os.devnull, os.O_RDWR)
        for fd in (0, 1, 2):
            os.dup2(null, fd)
        time.sleep(.3)
        info = tmux('display-message', '-p', '-t', pane,
                    '#{pane_tty} #{pane_top} #{pane_left} #{pane_height}').split()
        rows = tmux('capture-pane', '-p', '-t', pane).splitlines()
        found = next(i for i in range(len(rows)-1, -1, -1) if marker in rows[i])
        prefix = rows[found].partition(marker)[0]
        width = sum(0 if unicodedata.combining(c) else 2 if unicodedata.east_asian_width(c) in 'WF' else 1 for c in prefix)
        column = width-offset
        if column < 0 or found+size[1] > int(info[3]):
            return
        status = 0
        if tmux('show-options', '-gv', 'status-position') == 'top':
            v = tmux('show-options', '-gv', 'status')
            status = 1 if v == 'on' else int(v) if v.isdigit() else 0
        from sixel_frames import render_frame
        cw,ch = cell_size(pane=pane)
        image = render_frame(str(png),cw*10,ch*5)
        payload = position(image, status+int(info[1])+found+1,
                           int(info[2])+column+1, clear=True, sync=True)
        fd = os.open(info[0], os.O_WRONLY | os.O_NOCTTY)
        with os.fdopen(fd, 'wb') as out:
            out.write(payload)
    except (OSError, ValueError, IndexError, StopIteration):
        pass
    finally:
        os._exit(0)
