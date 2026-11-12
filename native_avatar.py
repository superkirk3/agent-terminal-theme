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
    """Return visibility and cell size in one tmux query; detached panes can idle."""
    if not pane or not os.environ.get('TMUX'): return True, metrics
    fields = graphics.tmux('display-message', '-p', '-t', pane,
        '#{window_active}|#{window_zoomed_flag}|#{pane_active}|#{session_attached}|'
        '#{window_cell_width}|#{window_cell_height}').split('|')
    if len(fields) != 6: return False, metrics
    active, zoomed, focused, attached, cw, ch = fields
    if cw.isdigit() and ch.isdigit() and int(cw) > 0 and int(ch) > 0:
        metrics = int(cw), int(ch)
    visible = (active == '1' and attached.isdigit() and int(attached) > 0
               and (zoomed != '1' or focused == '1'))
    return visible, metrics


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
    metrics = (16, 32)
    next_status = next_stats = 0
    visible = True
    paused = None
    frames = 0
    encoded_bytes = 0
    key = dimensions = size = None

    def report(hidden):
        write_stats(stats, {'frames': frames, 'key': key, 'canvas': dimensions,
                    'pane': [size.columns, size.lines] if size else None, 'cell': metrics,
                    'bottom_padding': bottom_padding, 'paused': hidden, 'bytes': encoded_bytes})

    try:
        while not seconds or time.monotonic()-start < seconds:
            if watch_socket and not Path(watch_socket).exists():
                break
            now = time.monotonic()
            pane = os.environ.get('TMUX_PANE', '')
            if now >= next_status:
                visible, metrics = pane_status(pane, metrics)
                next_status = now+1
            if not visible:
                if paused is not True: report(True)
                paused = True
                time.sleep(.5)
                continue
            if paused is True: previous = None
            paused = False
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
                        time.sleep(.2)
                        continue
                    raw = render_frame(str(frame), *dimensions, matte=BG)
                except (OSError, ValueError, struct.error, zlib.error):
                    # An incomplete/custom asset must not kill the image pane.
                    time.sleep(.2)
                    continue
                # Native tmux owns the pane, image, and cursor. No passthrough,
                # ancestor coordinates, manual erases, or DECSET 2026 are used.
                sys.stdout.buffer.write(b'\x1b[1;1H'+raw)
                sys.stdout.buffer.flush()
                frames += 1
                encoded_bytes += len(raw)
                previous = identity
            if now >= next_stats:
                report(False)
                next_stats = now+1
            time.sleep(.2)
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
