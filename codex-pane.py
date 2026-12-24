#!/usr/bin/env python3
"""Render the shared Claude cast/layout using Codex's own session metrics."""
import argparse
import json
import os
from pathlib import Path
import sys
import time
import zlib

import codex_hud_status as counters
import copilot_hud_status
import portable_images as graphics
import statusline as theme
import theme_config
import theme_sessions

# Polling periods in seconds. Text only changes about once per second, so it is
# rendered on that schedule while animation frames just swap placeholder cells.
STATE_BUSY, STATE_IDLE, STATE_HIDDEN = 1.0, 2.0, 5.0
VISIBILITY_SHOWN, VISIBILITY_HIDDEN = 2.0, 1.0
MAX_SLEEP = .5
ANIMATE_AFTER_ACTIVITY = 120


def avatar_id(slot):
    """One 24-bit image bank base (16 aligned slots) per physical footer."""
    return (zlib.crc32(f'agent-theme:{slot}'.encode()) & 0xfffff0) or 0x10


def delete_avatar(image_id, layers):
    return graphics.wrap(f'\x1b_Ga=d,d=I,i={image_id},q=2\x1b\\'.encode(), layers)


def osc7501_status(app, state, layers):
    """Report agent status to Rex/OSC-7501 terminals through tmux passthrough."""
    body = f'state={state}' if state == 'clear' or not app else f'state={state}:app={app}'
    return graphics.wrap(f'\x1b]7501;{body}\x1b\\'.encode(), layers)


class KittyAvatar:
    def __init__(self, instance, slot):
        self.image_id = avatar_id(slot)
        # Remove older positioned images owned by this footer, including after
        # replacing a renderer that did not get to run its finalizer.
        self.legacy_ids = {
            (zlib.crc32(f'agent-theme:{key}'.encode()) & 0x3fffffff) | 0x40000000
            for key in (instance, slot)
        }
        keys = [*theme.ANIMATIONS, *(f'{name}/{state}' for name, spec in theme.load_cast().items()
                                    for state in spec.get('states', {}))]
        self.legacy_ids.update(zlib.crc32(f'codex:{instance}:{key}'.encode()) | 0x80000000
                               for key in keys)
        self.started = False
        self.bank = 0
        self.active_ids = []
        self.pending_delete = []
        self.frame_interval = 0.3
        self.frame_index = 0
        self.last_tick = 0.0
        self.cycling = False

    def draw(self, key, layers, cycle=False):
        cleanup = b''.join(delete_avatar(i, layers) for i in sorted(self.legacy_ids))
        self.legacy_ids.clear()
        frames, gaps = theme.animation(key)
        self.started = True
        if cycle and frames:
            # Rex ignores Kitty a=f/a=a animation frames and can drop large/same-ID
            # delete+reupload bursts on Windows. Upload up to 8 static frames into
            # an alternating 2-bank ID range and animate by cycling placeholders.
            chosen, interval = theme.sample_animation(frames, gaps)
            next_bank = 1 - self.bank
            new_ids = [self.image_id + next_bank * 8 + i for i in range(len(chosen))]
            upload = b''.join(theme.kitty_static_payload(iid, f, layers)
                              for iid, f in zip(new_ids, chosen))
            self.pending_delete = list(self.active_ids)
            self.bank = next_bank
            self.active_ids = new_ids
            self.frame_interval = interval
            self.frame_index = 0
            self.last_tick = time.monotonic()
            self.cycling = True
            return cleanup + upload
        old = b''.join(delete_avatar(i, layers) for i in (self.active_ids or [self.image_id]))
        self.active_ids = [self.image_id]
        self.pending_delete = []
        self.frame_index = 0
        self.cycling = False
        # Virtual placements never position or move the terminal cursor. The
        # actual image location is the placeholder text owned by tmux.
        return cleanup + old + theme.kitty_payload(self.image_id, frames, gaps, layers)

    def flush_deletes(self, layers):
        if not self.pending_delete:
            return b''
        payload = b''.join(delete_avatar(i, layers) for i in self.pending_delete)
        self.pending_delete = []
        return payload

    def current_id(self, now_mono=None, animate=True):
        if self.cycling and len(self.active_ids) > 1 and animate:
            now_mono = time.monotonic() if now_mono is None else now_mono
            if now_mono - self.last_tick >= self.frame_interval:
                self.frame_index = (self.frame_index + 1) % len(self.active_ids)
                self.last_tick = now_mono
        return self.active_ids[self.frame_index] if self.active_ids else self.image_id

    def hide(self, layers):
        if not self.started and not self.active_ids and not self.pending_delete:
            return b''
        self.started = False
        ids = list(dict.fromkeys([*self.active_ids, *self.pending_delete])) or [self.image_id]
        self.active_ids = []
        self.pending_delete = []
        self.frame_index = 0
        self.cycling = False
        return b''.join(delete_avatar(i, layers) for i in ids)


def snapshot(state, cwd, identity, now, agent='codex'):
    rates = {}
    if state.get('limits'):
        _, limits = state['limits']
        for value in (limits.get('primary'), limits.get('secondary')):
            if not isinstance(value, dict):
                continue
            key = {300: 'five_hour', 10080: 'seven_day'}.get(value.get('window_minutes'))
            if key and (value.get('resets_at') or now+1) > now:
                rates[key] = {'used_percentage': value.get('used_percent'),
                              'resets_at': value.get('resets_at')}
    wanted = 'think' if state['busy'] else ('done' if now-state.get('ended', 0) < 60 else 'idle')
    if state['busy'] and max([v['used_percentage'] or 0 for v in rates.values()] or [0]) >= 80:
        wanted = 'power'
    result = {'session_id': agent+':'+identity, 'cwd': cwd,
            'model': {'display_name': state['model']}, 'effort_level': state['effort'],
            'context_window': {'context_window_size': state.get('context_window'),
                               'used_percentage': state['context_used']},
            'permission_mode': state.get('approval', 'on-request'), 'rate_limits': rates,
            '_agent': agent, '_context_unknown': not state.get('context_window'),
            '_activity_state': state.get('activity') or ('WORKING' if state['busy'] else 'IDLE'),
            '_cast_state': state.get('cast_state', wanted) if state['busy'] else wanted,
            '_display_label': 'WORKING' if state['busy'] else '',
            '_tokens_per_second': state['speed'], '_text_panel_only': True,
            '_speed_label': state.get('speed_label', 'AVG'),
            '_total_tokens': state.get('total_tokens'),
            'prompt_cache': {'hit_ratio': state.get('cache_ratio')}, '_image_protocol': ''}
    if state.get('tier_known'): result['service_tier'] = state.get('service_tier')
    if 'fast_mode' in state: result['fast_mode'] = state['fast_mode']
    return result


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


def visible_clients(args):
    """(visible, clients). Passthrough escapes bypass tmux's hidden-window safeguards."""
    visible, clients = graphics.pane_clients(os.environ.get('TMUX_PANE', ''))
    if visible and args.outer_socket:
        visible, clients = graphics.pane_clients(args.outer_pane, args.outer_socket)
    return visible, clients


def graphics_visible(args):
    return visible_clients(args)[0]


def graphics_slot(args):
    """Reuse the physical footer slot when a fresh CLI/HUD replaces an old one."""
    if args.outer_socket and args.outer_pane:
        return f'tmux:{args.outer_socket}:{args.outer_pane}'
    if os.environ.get('REX_BLOCK'): return 'rex:'+os.environ['REX_BLOCK']
    tty = os.environ.get('AGENT_THEME_TTY') or graphics.tmux('display-message', '-p', '#{client_tty}')
    return 'tty:'+tty if tty else args.instance


def preferences_signature():
    """Changes whenever agent-theme saves a selection, so it applies at once."""
    try:
        info = os.stat(theme_config.preferences_path())
        return info.st_mtime_ns, info.st_size
    except OSError:
        return None


def _write_paced(data, chunk_size=16384):
    if len(data) <= chunk_size:
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()
        return
    view = memoryview(data)
    for offset in range(0, len(view), chunk_size):
        sys.stdout.buffer.write(view[offset:offset + chunk_size])
        sys.stdout.buffer.flush()
        if offset + chunk_size < len(view):
            time.sleep(0.002)


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--since', type=float, required=True)
    p.add_argument('--cwd', required=True)
    p.add_argument('--session-id', default='')
    p.add_argument('--instance', required=True)
    p.add_argument('--outer-socket', default='')
    p.add_argument('--outer-pane', default='')
    p.add_argument('--native-state', default='')
    p.add_argument('--watch-socket', default='')
    p.add_argument('--owner-pid', type=int, default=0)
    p.add_argument('--agent', choices=('codex', 'copilot'), default='codex')
    args = p.parse_args()
    args.log = None
    copilot = args.agent == 'copilot'
    adapter = copilot_hud_status if copilot else counters
    owner_session = theme_sessions.owned_copilot_session if copilot else theme_sessions.owned_codex_session
    home = Path(os.environ.get('COPILOT_HOME' if copilot else 'CODEX_HOME', Path.home()/('.copilot' if copilot else '.codex')))
    if args.session_id:
        args.log = adapter.session_by_id(home, args.session_id)
    # A footer can use the full five lines of every Claude layout.
    os.environ['LINES'] = '30'
    # The Windows Terminal native SIXEL pane owns its rendering separately.
    native = bool(args.native_state)
    previous_rows = previous_image = None
    previous_osc_status = None
    state = None
    owned = ''
    discovered_id = ''
    bound = None
    next_state = next_owner = next_visibility = 0
    render_needed = True
    rendered_size = saved_preferences = None
    last_active_at = time.time()
    clients = ()
    visible = True if native else False
    layers = 2 if args.outer_socket else 1
    avatar = None if native else KittyAvatar(args.instance, graphics_slot(args))
    ans_cache = {}
    session_identity = args.session_id or args.instance
    tty_state = _disable_tty_echo()
    sys.stdout.buffer.write(b'\x1b[2J\x1b[H\x1b[?25l')
    try:
        while True:
            if args.watch_socket and not Path(args.watch_socket).exists():
                break
            now = time.time()
            # Visibility first: a pane that just became visible refreshes at once.
            if now >= next_visibility:
                was_visible = visible
                if avatar is not None:
                    visible, clients = visible_clients(args)
                    next_visibility = now + (VISIBILITY_SHOWN if visible and clients else VISIBILITY_HIDDEN)
                elif os.environ.get('TMUX_PANE'):
                    # Throttle background WSL tmux windows without dropping heartbeats.
                    visible, _ = graphics.pane_visibility_and_session(os.environ['TMUX_PANE'])
                    next_visibility = now + 2.0
                else:
                    next_visibility = now + 60.0
                if visible != was_visible:
                    render_needed = True
                    if visible: next_state = 0
            try:
                size = os.get_terminal_size()
                if size.lines != 5 and os.environ.get('TMUX_PANE'):
                    graphics.tmux('resize-pane', '-t', os.environ['TMUX_PANE'], '-y', '5')
                    size = os.get_terminal_size()
            except OSError:
                time.sleep(.25)
                continue
            if now >= next_state:
                if args.owner_pid and now >= next_owner:
                    owned = owner_session(args.owner_pid, home)
                    if not copilot and not owned and not args.session_id and not discovered_id:
                        claimed = {
                            r.get('session_id', '')
                            for r in theme_sessions.records(now)
                            if r.get('agent') == 'codex' and r.get('session_id')
                        }
                        found = counters.discover_new_session(home, args.cwd, args.since, exclude_ids=claimed)
                        if found:
                            discovered_id, args.log = found
                    next_owner = now + (10.0 if (owned or discovered_id) else 3.0)
                if args.owner_pid:
                    # Explicit resume/session IDs remain authoritative when a
                    # CLI delegates its file writer outside this process tree.
                    wanted = owned or args.session_id or discovered_id
                    # Finding a rollout walks the sessions tree, so keep the match.
                    if wanted != bound or not args.log or not Path(args.log).exists():
                        args.log = adapter.session_by_id(home, wanted) if wanted else None
                        bound = wanted
                    state = adapter.session_counters(args.log, now, counters.config_model(home) if not copilot else None)
                elif copilot: state = adapter.session_counters(args.log, now)
                else: state = counters.current_state(args, now, home)
                if not copilot and isinstance(state, dict):
                    state['limits'] = counters.merge_limits(
                        state.get('limits'), counters.latest_account_limits(home, now), now)
                session_identity = owned or args.session_id or discovered_id or args.instance
                next_state = now + (STATE_HIDDEN if not visible else
                                    STATE_BUSY if state.get('busy') else STATE_IDLE)
                render_needed = True
            show_avatar = not native and size.columns >= 24
            allow_env_fallback = not args.outer_socket
            use_kitty = show_avatar and clients and all(
                graphics.client_supports_kitty(client[2], os.environ, allow_env_fallback=allow_env_fallback)
                for client in clients)
            use_cycle = bool(use_kitty and any(
                graphics.client_needs_frame_cycling(client[2], os.environ, allow_env_fallback=allow_env_fallback)
                for client in clients))
            text_column = 13 if show_avatar else 1
            preferences = preferences_signature()
            if render_needed or size != rendered_size or preferences != saved_preferences:
                os.environ['COLUMNS'] = str(max(60, size.columns + (12 if native else 0)))
                data = snapshot(state, args.cwd, session_identity, now, args.agent)
                data['_theme_session_aliases'] = [args.instance]
                data['_theme_observer'] = args.instance
                try:
                    text = theme.render(data, now)
                    rows = text.splitlines()[:5]
                    key, png = theme.PORTRAIT if len(theme.PORTRAIT) >= 2 else ('', None)
                except Exception:
                    time.sleep(.5)
                    continue
                render_needed, rendered_size, saved_preferences = False, size, preferences
            out = b''
            image = None
            portrait = []
            if state.get('busy'):
                last_active_at = now
            if native:
                image = (key, bool(state.get('busy')))
                if image != previous_image:
                    target = Path(args.native_state)
                    temporary = target.with_suffix('.tmp')
                    temporary.write_text(json.dumps({'key': key, 'busy': bool(state.get('busy'))}))
                    temporary.replace(target)
            elif use_kitty and png:
                image = (key, clients, use_cycle)
                if image != previous_image:
                    out += avatar.draw(key, layers, cycle=use_cycle)
                    last_active_at = now
                animate = bool(state.get('busy') or now - last_active_at < ANIMATE_AFTER_ACTIVITY)
                portrait = theme.kitty_slot_rows(avatar.current_id(time.monotonic(), animate=animate))
            elif show_avatar and png:
                # A shared window containing an unsupported client gets a
                # fixed-cell ANSI portrait. No raw cursor writes can escape.
                folder = png.parent
                if folder not in ans_cache:
                    frame = next((p for p in sorted(folder.glob('*.png')) if not p.name.startswith('.')), png)
                    try:
                        ans_cache[folder] = frame.with_suffix('.ans').read_text().splitlines()[:5]
                    except OSError:
                        ans_cache[folder] = []
                portrait = ans_cache[folder]
            if avatar is not None and not (use_kitty and png):
                out += avatar.hide(layers)
            previous_image = image
            current_rows = (rows, portrait, image if use_kitty else None, size.columns, text_column)
            if current_rows != previous_rows:
                text_unchanged = (previous_rows is not None
                                  and previous_rows[0] == rows
                                  and previous_rows[2] == current_rows[2]
                                  and previous_rows[3] == size.columns
                                  and previous_rows[4] == text_column)
                if text_unchanged and portrait:
                    for index in range(min(size.lines, 5)):
                        image_row = portrait[index].encode() if index < len(portrait) else b''
                        out += f'\x1b[{index+1};1H'.encode() + image_row
                else:
                    last_active_at = now
                    for index in range(min(size.lines, 5)):
                        image_row = portrait[index].encode() if index < len(portrait) else b''
                        text_row = (theme.clip(rows[index], size.columns - text_column + 1).encode()
                                    if index < len(rows) else b'')
                        out += f'\x1b[{index+1};1H\x1b[2K'.encode() + image_row
                        out += f'\x1b[{index+1};{text_column}H'.encode() + text_row
                previous_rows = current_rows
            if avatar is not None and use_kitty:
                out += avatar.flush_deletes(layers)
            if not native and not args.outer_socket and args.agent == 'codex' and use_cycle:
                osc_state = 'working' if state.get('busy') else 'idle'
                if osc_state != previous_osc_status:
                    out += osc7501_status('codex', osc_state, layers)
                    previous_osc_status = osc_state
            if out:
                _write_paced(out+b'\x1b[?25l')
            if not visible:
                delay = 1.0
            elif native:
                delay = MAX_SLEEP
            elif use_kitty and avatar.cycling and len(avatar.active_ids) > 1 and (
                    state.get('busy') or now - last_active_at < ANIMATE_AFTER_ACTIVITY):
                delay = min(MAX_SLEEP, max(.02, avatar.last_tick + avatar.frame_interval - time.monotonic()))
            else:
                delay = MAX_SLEEP
            time.sleep(delay)
    except (KeyboardInterrupt, BrokenPipeError):
        pass
    finally:
        if previous_osc_status is not None:
            sys.stdout.buffer.write(osc7501_status('codex', 'clear', layers))
        if avatar is not None:
            sys.stdout.buffer.write(avatar.hide(layers))
        sys.stdout.buffer.write(b'\x1b[0m\x1b[?25h')
        sys.stdout.buffer.flush()
        _restore_tty(tty_state)


if __name__ == '__main__':
    main()
