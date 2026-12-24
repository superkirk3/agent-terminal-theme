#!/usr/bin/env python3
"""Draw native tmux SIXEL in a dedicated pane, with space below every frame."""
import argparse
import json
import os
from pathlib import Path
import sys
import struct
import time
import zlib

import portable_images as graphics
from sixel_frames import load_frame, render_frame

ROOT = Path(__file__).resolve().parent
BG = (40, 44, 52)
STYLE = b'\x1b[0m\x1b[48;2;40;44;52m\x1b[38;2;230;234;242m'
FRAME_INTERVAL = 1/3
INPUT_QUIET_SECONDS = 2
IDLE_PAUSE_SECONDS = 120
CLIENT_POLL_SECONDS = 5


def canvas(columns, rows, cw, ch, bottom_padding=1):
    # The last SIXEL band is six pixels high even when the raster declaration
    # names fewer pixels. Native tmux rescales to each attached client's cells,
    # so rounding the source height to six alone does not prevent an overflow.
    # Reserve a complete text row after scaling. Never draw in a one-row pane.
    usable = min(rows, 5)-bottom_padding
    if usable < 1:
        return None
    return min(columns, 12)*cw, max(6, usable*ch//6*6)


def folder_for(key):
    if not isinstance(key, str) or len(key.split('/')) != 2:
        return None
    root = ROOT/'assets/cast'
    folder = (root/key).resolve()
    return folder if folder.is_relative_to(root.resolve()) and folder.is_dir() else None


def pane_status(pane, metrics):
    """Read visibility, cell size and last session input in one tmux query."""
    if not pane or not os.environ.get('TMUX'): return True, metrics, None
    fields = graphics.tmux('display-message', '-p', '-t', pane,
        '#{window_active}|#{window_zoomed_flag}|#{pane_active}|#{session_attached}|'
        '#{window_cell_width}|#{window_cell_height}|#{session_activity}').split('|')
    if len(fields) != 7: return False, metrics, None
    active, zoomed, focused, attached, cw, ch, activity = fields
    if cw.isdigit() and ch.isdigit() and int(cw) > 0 and int(ch) > 0:
        metrics = int(cw), int(ch)
    visible = (active == '1' and attached.isdigit() and int(attached) > 0
               and (zoomed != '1' or focused == '1'))
    return visible, metrics, int(activity) if activity.isdigit() else None


def recent_input(activity, now):
    # tmux updates session_activity on client input/attachment, not pane output.
    # Only the timestamp is read: no key bindings, hooks or input capture.
    return activity is not None and 0 <= now-activity < INPUT_QUIET_SECONDS


def idle_session(activity, now):
    # Stop continuous graphics traffic after two minutes without user input so
    # an unattended overnight tmux session never accumulates gigabytes of frames.
    return activity is not None and now - activity >= IDLE_PAUSE_SECONDS


def _write_paced(data, chunk_size=16384):
    view = memoryview(data)
    for offset in range(0, len(view), chunk_size):
        sys.stdout.buffer.write(view[offset:offset + chunk_size])
        sys.stdout.buffer.flush()
        if offset + chunk_size < len(view):
            time.sleep(0.002)


def write_stats(path, data):
    if not path: return
    temporary = Path(path+'.tmp')
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w') as stream: json.dump(data, stream)
    temporary.replace(path)


def client_state(pane):
    """Choose ('sixel'|'kitty'|'ansi', clients) from clients viewing this session.

    Prevents tmux from rendering 'SIXEL IMAGE (12x4)' fallback text over the
    HUD when a non-SIXEL client such as Rex attaches to a WSL tmux session.
    """
    if not pane or not os.environ.get('TMUX'):
        return 'sixel', ()
    info = graphics.tmux('display-message', '-p', '-t', pane,
                         '#{session_id}|#{allow-passthrough}')
    session, _, passthrough = info.partition('|')
    if not session:
        return 'sixel', ()
    raw = graphics.tmux('list-clients', '-t', session, '-F',
                        '#{client_pid}|#{client_created}|#{client_termtype}|'
                        '#{client_termfeatures}|#{client_flags}|#{client_activity}')
    records = graphics.parse_clients(raw)
    if not records:
        return 'sixel', ()
    active = graphics.select_active_clients(records)
    identities = tuple((c[0], c[1], c[2]) for c in active)
    if all('sixel' in c[3].split(',') for c in active):
        return 'sixel', identities
    if passthrough in ('on', 'all') and all(graphics.supports_kitty_cells(c[2]) for c in active):
        return 'kitty', identities
    return 'ansi', identities


def client_mode(pane):
    return client_state(pane)[0]


def _kitty_id(pane):
    return (zlib.crc32(f'agent-theme:native:{pane}'.encode()) & 0xfffff0) or 0x10


def _delete_kitty(image_id):
    return graphics.wrap(f'\x1b_Ga=d,d=I,i={image_id},q=2\x1b\\'.encode(), 1)


def _delete_kitty_ids(image_ids):
    return b''.join(_delete_kitty(iid) for iid in image_ids)


def _sixel_static_only():
    """Avoid continuous SIXEL LRU evictions on tmux 3.6/3.6a (CVE-2026-11623)."""
    if not os.environ.get('TMUX'):
        return False
    version = graphics.tmux('display-message', '-p', '#{version}').strip().lower()
    return version in ('3.6', '3.6a')


def _first_frame(folder):
    if not folder:
        return None
    return next((p for p in sorted(folder.glob('*.png')) if not p.name.startswith('.')), None)


def _ansi_rows(folder):
    portrait = next((p for p in sorted(folder.glob('*.ans')) if not p.name.startswith('.')), None)
    if portrait is None:
        return []
    try:
        return portrait.read_text(encoding='utf-8').splitlines()[:5]
    except OSError:
        return []


def _disable_tty_echo():
    try:
        import termios
        fd = sys.stdin.fileno()
        saved = termios.tcgetattr(fd)
        updated = list(saved)
        updated[3] = updated[3] & ~termios.ECHO
        termios.tcsetattr(fd, termios.TCSANOW, updated)
        termios.tcflush(fd, termios.TCIFLUSH)
        return fd, saved
    except Exception:
        return None


def _restore_tty(state):
    if not state:
        return
    try:
        import termios
        fd, saved = state
        termios.tcsetattr(fd, termios.TCSANOW, saved)
    except Exception:
        pass


def _sync_pane_style(pane, mode):
    """Match pane background to renderer: #282c34 matte for SIXEL, default for Kitty/ANSI.

    Explicit cell background colors (48;2;40;44;52) on Kitty Unicode placeholder
    cells hide or obscure the image in Rex/Ghostty-based renderers.
    """
    if not pane or not os.environ.get('TMUX'):
        return
    style = 'bg=#282c34' if mode == 'sixel' else 'default'
    targets = [pane]
    owner = graphics.tmux('show-options', '-pqv', '-t', pane, '@agent-theme-owner')
    if owner:
        listing = graphics.tmux('list-panes', '-t', pane, '-F', '#{pane_id}|#{@agent-theme-owner}')
        for line in listing.splitlines():
            pid, _, p_owner = line.partition('|')
            if pid and p_owner == owner and pid not in targets:
                targets.append(pid)
    for target in targets:
        graphics.tmux('select-pane', '-t', target, '-P', style)


def paint(key_provider, seconds=0, stats='', bottom_padding=1, watch_socket='', busy_provider=None):
    tty_state = _disable_tty_echo()
    sys.stdout.buffer.write(b'\x1b[0m\x1b[2J\x1b[?25l')
    start = time.monotonic()
    previous = None
    previous_raw = None
    previous_mode = None
    metrics = (16, 32)
    next_status = next_stats = next_clients = 0
    visible = True
    mode = 'sixel'
    clients = ()
    pause_reason = None
    activity = None
    frames = 0
    encoded_bytes = 0
    key = dimensions = size = None
    kitty_live = False
    kitty_slot = _kitty_id(os.environ.get('TMUX_PANE', 'default'))
    kitty_bank = 0
    kitty_ids = []
    kitty_frame = 0
    kitty_interval = FRAME_INTERVAL
    next_kitty_tick = 0.0
    sixel_static = _sixel_static_only()
    ans_cache = {}

    def report(reason):
        write_stats(stats, {'frames': frames, 'key': key, 'canvas': dimensions,
                    'pane': [size.columns, size.lines] if size else None, 'cell': metrics,
                    'bottom_padding': bottom_padding, 'paused': reason is not None,
                    'pause_reason': reason, 'max_fps': 1/FRAME_INTERVAL, 'bytes': encoded_bytes,
                    'mode': mode})

    try:
        while not seconds or time.monotonic()-start < seconds:
            if watch_socket and not Path(watch_socket).exists():
                break
            now = time.monotonic()
            pane = os.environ.get('TMUX_PANE', '')
            if now >= next_status:
                was_visible = visible
                visible, metrics, activity = pane_status(pane, metrics)
                if visible and (now >= next_clients or not was_visible):
                    mode, clients = client_state(pane)
                    next_clients = now + CLIENT_POLL_SECONDS
                next_status = now+1
            now_wall = time.time()
            if not visible:
                reason = 'hidden'
            elif mode == 'sixel' and recent_input(activity, now_wall):
                reason = 'input'
            elif mode == 'sixel' and previous is not None and idle_session(activity, now_wall):
                reason = 'idle'
            else:
                reason = None
            if reason:
                if reason == 'hidden' and kitty_live:
                    sys.stdout.buffer.write(_delete_kitty_ids(kitty_ids or [kitty_slot]))
                    sys.stdout.buffer.flush()
                    kitty_live = False
                    kitty_ids = []
                if pause_reason != reason:
                    report(reason)
                    next_stats = now+1
                pause_reason = reason
                time.sleep(1.0 if reason == 'idle' else (FRAME_INTERVAL if visible else .5))
                continue
            if pause_reason == 'hidden' or mode != previous_mode:
                if kitty_live and mode != 'kitty':
                    sys.stdout.buffer.write(_delete_kitty_ids(kitty_ids or [kitty_slot]))
                    sys.stdout.buffer.flush()
                    kitty_live = False
                    kitty_ids = []
                if mode != previous_mode:
                    _sync_pane_style(pane, mode)
                    clear = STYLE if mode == 'sixel' else b'\x1b[0m'
                    sys.stdout.buffer.write(clear + b'\x1b[2J\x1b[H')
                    sys.stdout.buffer.flush()
                previous = previous_raw = None
                previous_mode = mode
            pause_reason = None
            try:
                size = os.get_terminal_size()
                if size.lines != 5 or size.columns != 12:
                    graphics.tmux('resize-pane', '-t', pane, '-x', '12', '-y', '5')
                    size = os.get_terminal_size()
            except OSError:
                time.sleep(FRAME_INTERVAL)
                continue
            key = key_provider()
            folder = folder_for(key)
            dimensions = canvas(size.columns, size.lines, *metrics, bottom_padding)
            col = 2 if size.columns >= 11 else 1
            if mode == 'kitty':
                is_rex = any(graphics.client_needs_frame_cycling(c[2]) for c in clients)
                if folder and ('kitty', key, clients, is_rex) != previous:
                    import statusline as theme
                    anim_frames, anim_gaps = theme.animation(key)
                    if anim_frames:
                        if is_rex:
                            chosen, kitty_interval = theme.sample_animation(anim_frames, anim_gaps)
                            next_bank = 1 - kitty_bank
                            new_ids = [kitty_slot + next_bank * 8 + i for i in range(len(chosen))]
                            payload = b''.join(theme.kitty_static_payload(iid, f, 1)
                                               for iid, f in zip(new_ids, chosen))
                            rows = theme.kitty_slot_rows(new_ids[0])
                            old_deletes = _delete_kitty_ids(kitty_ids)
                            out = payload
                            for idx, row in enumerate(rows[:min(size.lines, 5)]):
                                out += f'\x1b[{idx+1};1H\x1b[0m\x1b[2K\x1b[{idx+1};{col}H'.encode() + row.encode()
                            out += old_deletes
                            _write_paced(out + b'\x1b[?25l')
                            kitty_bank = next_bank
                            kitty_ids = new_ids
                            kitty_frame = 0
                            next_kitty_tick = now + kitty_interval
                        else:
                            payload = _delete_kitty_ids(kitty_ids or [kitty_slot]) + theme.kitty_payload(
                                kitty_slot, anim_frames, anim_gaps, 1)
                            rows = theme.kitty_slot_rows(kitty_slot)
                            out = payload
                            for idx, row in enumerate(rows[:min(size.lines, 5)]):
                                out += f'\x1b[{idx+1};1H\x1b[0m\x1b[2K\x1b[{idx+1};{col}H'.encode() + row.encode()
                            _write_paced(out + b'\x1b[?25l')
                            kitty_ids = [kitty_slot]
                            kitty_frame = 0
                        kitty_live = True
                        frames += 1
                        encoded_bytes += len(out)
                        previous = ('kitty', key, clients, is_rex)
                elif (is_rex and len(kitty_ids) > 1 and now >= next_kitty_tick
                      and ((busy_provider and busy_provider()) or not idle_session(activity, now_wall))):
                    import statusline as theme
                    kitty_frame = (kitty_frame + 1) % len(kitty_ids)
                    rows = theme.kitty_slot_rows(kitty_ids[kitty_frame])
                    out = b''
                    for idx, row in enumerate(rows[:min(size.lines, 5)]):
                        out += f'\x1b[{idx+1};1H\x1b[0m\x1b[2K\x1b[{idx+1};{col}H'.encode() + row.encode()
                    sys.stdout.buffer.write(out + b'\x1b[?25l')
                    sys.stdout.buffer.flush()
                    next_kitty_tick = now + kitty_interval
            elif mode == 'ansi':
                if folder and ('ansi', key) != previous:
                    rows = ans_cache.get(key)
                    if rows is None:
                        rows = _ansi_rows(folder)
                        ans_cache[key] = rows
                    out = b'\x1b[0m\x1b[2J'
                    for idx, row in enumerate(rows[:min(size.lines, 5)]):
                        out += f'\x1b[{idx+1};{col}H'.encode() + row.encode()
                    sys.stdout.buffer.write(out + b'\x1b[?25l')
                    sys.stdout.buffer.flush()
                    frames += 1
                    encoded_bytes += len(out)
                    previous = ('ansi', key)
            else:
                frame = (_first_frame(folder) if sixel_static else graphics.frame_at(folder, time.time())) if folder else None
                identity = (str(frame), dimensions)
                if frame and dimensions and identity != previous:
                    try:
                        _, _, _, pixels = load_frame(str(frame))
                        # Some source animations contain completely transparent
                        # transition frames. Retain the visible frame through them.
                        if pixels.count(255) == len(pixels):
                            time.sleep(FRAME_INTERVAL)
                            continue
                        raw = render_frame(str(frame), *dimensions, matte=BG)
                    except (OSError, ValueError, struct.error, zlib.error):
                        # An incomplete/custom asset must not kill the image pane.
                        time.sleep(FRAME_INTERVAL)
                        continue
                    # Native tmux owns the pane, image, and cursor. No passthrough,
                    # ancestor coordinates, manual erases, or DECSET 2026 are used.
                    # Different source frame files can produce the same picture.
                    # Avoid allocating another terminal image for unchanged pixels.
                    if raw != previous_raw:
                        sys.stdout.buffer.write(b'\x1b[1;1H'+raw)
                        sys.stdout.buffer.flush()
                        frames += 1
                        encoded_bytes += len(raw)
                        previous_raw = raw
                    previous = identity
            if now >= next_stats:
                report(None)
                next_stats = now+1
            time.sleep(FRAME_INTERVAL)
    except (KeyboardInterrupt, BrokenPipeError):
        pass
    finally:
        if kitty_live:
            try:
                sys.stdout.buffer.write(_delete_kitty_ids(kitty_ids or [kitty_slot]))
                sys.stdout.buffer.flush()
            except OSError:
                pass
        _restore_tty(tty_state)


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--state', required=True)
    p.add_argument('--watch-socket', default='')
    p.add_argument('--stats', default='')
    args = p.parse_args()
    state_path = Path(args.state)
    cached = [None, None, False]
    def _read_state():
        try:
            st = state_path.stat()
            sig = (st.st_mtime_ns, st.st_size)
            if sig != cached[0]:
                data = json.loads(state_path.read_text())
                cached[:] = [sig, data.get('key'), bool(data.get('busy'))]
        except (OSError, ValueError, AttributeError):
            pass
    def key():
        _read_state()
        return cached[1]
    def busy():
        _read_state()
        return cached[2]
    paint(key, stats=args.stats, watch_socket=args.watch_socket, busy_provider=busy)


if __name__ == '__main__':
    main()
