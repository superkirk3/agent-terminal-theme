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


def write_stats(path, data):
    if not path: return
    temporary = Path(path+'.tmp')
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w') as stream: json.dump(data, stream)
    temporary.replace(path)


def paint(key_provider, seconds=0, stats='', bottom_padding=1, watch_socket=''):
    sys.stdout.buffer.write(STYLE+b'\x1b[2J\x1b[?25l')
    start = time.monotonic()
    previous = None
    previous_raw = None
    metrics = (16, 32)
    next_status = next_stats = 0
    visible = True
    pause_reason = None
    activity = None
    frames = 0
    encoded_bytes = 0
    key = dimensions = size = None

    def report(reason):
        write_stats(stats, {'frames': frames, 'key': key, 'canvas': dimensions,
                    'pane': [size.columns, size.lines] if size else None, 'cell': metrics,
                    'bottom_padding': bottom_padding, 'paused': reason is not None,
                    'pause_reason': reason, 'max_fps': 1/FRAME_INTERVAL, 'bytes': encoded_bytes})

    try:
        while not seconds or time.monotonic()-start < seconds:
            if watch_socket and not Path(watch_socket).exists():
                break
            now = time.monotonic()
            pane = os.environ.get('TMUX_PANE', '')
            if now >= next_status:
                visible, metrics, activity = pane_status(pane, metrics)
                next_status = now+1
            reason = 'hidden' if not visible else 'input' if recent_input(activity, time.time()) else None
            if reason:
                if pause_reason != reason:
                    report(reason)
                    next_stats = now+1
                pause_reason = reason
                time.sleep(FRAME_INTERVAL if visible else .5)
                continue
            if pause_reason == 'hidden': previous = previous_raw = None
            pause_reason = None
            size = os.get_terminal_size()
            if size.lines != 5 or size.columns != 12:
                graphics.tmux('resize-pane', '-t', pane, '-x', '12', '-y', '5')
                size = os.get_terminal_size()
            key = key_provider()
            folder = folder_for(key)
            dimensions = canvas(size.columns, size.lines, *metrics, bottom_padding)
            frame = graphics.frame_at(folder, time.time()) if folder else None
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


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--state', required=True)
    p.add_argument('--watch-socket', default='')
    p.add_argument('--stats', default='')
    args = p.parse_args()
    def key():
        try:
            return json.loads(Path(args.state).read_text()).get('key')
        except (OSError, ValueError, AttributeError):
            return None
    paint(key, stats=args.stats, watch_socket=args.watch_socket)


if __name__ == '__main__':
    main()
