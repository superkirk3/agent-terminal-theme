#!/usr/bin/env python3
"""Agent theme switcher: choose persistent characters and layouts locally."""
import argparse
import json
import os
from pathlib import Path
import random
import shlex
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent
if not (ROOT/'theme_config.py').is_file(): ROOT = ROOT.parent
sys.path.insert(0, str(ROOT))
import theme_config as config
import theme_sessions as sessions


def show(target=None):
    preferences = config.load_preferences(strict=True)
    if target:
        agent, identity = target['agent'], target['session_id']
        profiles = preferences.get('sessions', {}).get(agent, {})
        saved = {}
        for value in (*target.get('aliases', []), identity): saved.update(profiles.get(value, {}))
        print(f"{agent}:{identity}: cast={saved.get('cast', '<inherit>')}  style={saved.get('style', '<inherit>')}  rotation={saved.get('rotation', '<inherit>')}  interval={saved.get('interval', '<inherit>')}")
        print('Session overrides take priority over environment and client defaults.')
        return
    for agent in config.AGENTS:
        saved = preferences.get(agent, {})
        effective = config.effective_preferences(agent, preferences=preferences, include_visuals=True)
        print(f"{agent}: cast={effective['cast']}  style={effective['style']}  rotation={effective['rotation']}  interval={effective['interval']}s")
        if any(effective[field] != saved.get(field, 'random') for field in ('cast', 'style')):
            print('  Environment overrides saved preferences for this shell.')


def printable(value):
    return ''.join(char if char.isprintable() else '?' for char in str(value))


def show_sessions(agent='all', include_stale=False, as_json=False):
    rows = sessions.records(agent, include_stale)
    if as_json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
    elif not rows:
        print('No recently refreshed sessions. Use --all for older entries; upgrade old Codex HUDs with agent-theme refresh.')
    else:
        print('AGENT   SESSION ID / HUD ID                         CAST       STYLE     PROJECT')
        for row in rows:
            choice = row.get('choices', {})
            print(f"{row['agent']:7} {row['session_id']:42} {choice.get('cast', '?'):10} "
                  f"{choice.get('style', '?'):9} {printable(row.get('cwd', ''))}")


def _target_choices(initial_agent='all', initial_session=None):
    """Build ordered target scopes for the live FZF switcher."""
    cwd = ''
    try:
        cwd = str(Path.cwd().resolve())
    except OSError:
        pass
    targets = [{'kind': 'all', 'agent': 'all', 'session_id': None, 'aliases': [], 'label': 'All clients'}]
    running = sessions.records()
    # Surface any running session matching the current working directory right after All.
    def _matches_cwd(row):
        raw = row.get('cwd', '')
        if not cwd or not raw:
            return False
        try:
            return str(Path(raw).expanduser().resolve()) == cwd
        except OSError:
            return False

    ordered_sessions = sorted(running, key=lambda row: (0 if _matches_cwd(row) else 1, row.get('agent', ''), row.get('session_id', '')))
    for row in ordered_sessions:
        proj = Path(row.get('cwd', '')).name or row.get('cwd', '')
        tag = f"Session {row['agent']}:{row['session_id'][:10]}"
        if proj:
            tag += f' ({printable(proj)})'
        targets.append({
            'kind': 'session',
            'agent': row['agent'],
            'session_id': row['session_id'],
            'aliases': list(row.get('aliases', ())),
            'label': tag,
        })
    for agent in config.AGENTS:
        targets.append({'kind': 'agent', 'agent': agent, 'session_id': None, 'aliases': [], 'label': f'{agent.capitalize()} defaults'})

    selected_idx = 0
    if initial_session is not None:
        sid = initial_session['session_id']
        for idx, item in enumerate(targets):
            if item['session_id'] == sid and item['agent'] == initial_session['agent']:
                selected_idx = idx
                break
        else:
            targets.insert(0, {
                'kind': 'session',
                'agent': initial_session['agent'],
                'session_id': sid,
                'aliases': list(initial_session.get('aliases', ())),
                'label': f"Session {initial_session['agent']}:{sid[:10]}",
            })
            selected_idx = 0
    elif initial_agent != 'all':
        for idx, item in enumerate(targets):
            if item['kind'] == 'agent' and item['agent'] == initial_agent:
                selected_idx = idx
                break
    return targets, selected_idx


def _current_selection(target):
    agent = 'codex' if target['agent'] == 'all' else target['agent']
    eff = config.effective_preferences(
        agent,
        session_id=target.get('session_id'),
        session_aliases=target.get('aliases', ()),
    )
    return eff['cast'], eff['style']


def _restore_snapshot(prefs_path, had_prefs, original_text):
    if had_prefs and original_text is not None:
        prefs_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        prefs_path.write_text(original_text, encoding='utf-8')
        prefs_path.chmod(0o600)
    elif not had_prefs and prefs_path.exists():
        prefs_path.unlink(missing_ok=True)
    config._PREFS_CACHE.clear()


def _apply_state(state):
    prefs_path = config.preferences_path()
    if 'had_prefs' in state:
        _restore_snapshot(prefs_path, state['had_prefs'], state.get('original_text'))
    target = state['targets'][state['target_idx']]
    config.save_selection(
        target['agent'],
        cast=state['cast'],
        style=state['style'],
        session_id=target.get('session_id'),
        session_aliases=target.get('aliases', ()),
    )


SHUFFLE_KEY = '__shuffle__'


def shuffle_all(seed=None):
    """Assign fresh distinct random (cast, style) pairs to all running sessions and defaults."""
    rng = random.Random(seed) if seed is not None else random
    casts = list(config.catalog())
    styles = list(config.STYLES)
    if not casts or not styles:
        raise ValueError('No casts or styles available to shuffle')
    rng.shuffle(casts)
    rng.shuffle(styles)

    summary = []
    # Randomize each client default first.
    for idx, agent in enumerate(config.AGENTS):
        cast = casts[idx % len(casts)]
        style = styles[idx % len(styles)]
        config.save_selection(agent, cast=cast, style=style, clear_sessions=True)
        summary.append((f'{agent} default', cast, style, ''))

    # Assign distinct fresh combos to every running session so each window looks unique.
    running = sessions.records()
    rng.shuffle(casts)
    rng.shuffle(styles)
    for idx, row in enumerate(running):
        cast = casts[idx % len(casts)]
        style = styles[idx % len(styles)]
        config.save_selection(
            row['agent'],
            cast=cast,
            style=style,
            session_id=row['session_id'],
            session_aliases=row.get('aliases', ()),
        )
        proj = Path(row.get('cwd', '')).name or row.get('cwd', '')
        summary.append((f"{row['agent']}:{row['session_id'][:10]}", cast, style, printable(proj)))

    print(f'Shuffled {len(running)} running session(s) + {len(config.AGENTS)} client defaults:')
    for label, cast, style, proj in summary:
        extra = f'  ({proj})' if proj else ''
        print(f'  {label:<20} -> {cast:<10} / {style:<10}{extra}')
    return summary


def _format_cast_rows():
    """Return (rows, ordered_keys) for FZF with a top shuffle-all button and RGB swatches."""
    catalog = config.catalog()
    rows = [
        f'{SHUFFLE_KEY}\t\x1b[1;38;2;255;199;44m🎲 一键全部随机更新\x1b[0m \x1b[38;2;148;163;184m· 所有会话和默认配置各自随机换新角色 + 新布局 (Ctrl-A)\x1b[0m',
        'random\t\x1b[38;2;148;163;184m✦\x1b[0m \x1b[1mrandom    \x1b[0m 随机角色 · 每会话固定',
    ]
    keys = [SHUFFLE_KEY, 'random']
    for key, spec in catalog.items():
        keys.append(key)
        r, g, b = spec.get('accent', [148, 163, 184])
        name = spec.get('name', key)
        members = spec.get('members') or {}
        extra = ''
        if members:
            member_names = ' / '.join(m.get('name', k) for k, m in members.items())
            extra = f' \x1b[38;2;122;134;156m· {member_names}\x1b[0m'
        rows.append(f'{key}\t\x1b[38;2;{r};{g};{b}m●\x1b[0m \x1b[1m{key:<10}\x1b[0m {name}{extra}')
    return rows, keys


def _style_strip(active_style):
    items = [*config.STYLES, 'random']
    parts = []
    for item in items:
        if item == active_style:
            parts.append(f'\x1b[1;38;2;18;22;32;48;2;114;200;255m {item.upper()} \x1b[0m')
        else:
            parts.append(f'\x1b[38;2;138;150;170m{item}\x1b[0m')
    return '  '.join(parts)


PREVIEW_ID_BASE = 0x5a7f00


def _detect_preview_graphics():
    """Choose ('kitty'|'sixel'|'ansi', tty_path, wrap_layers) for the FZF preview pane."""
    import portable_images as graphics
    import statusline
    if os.environ.get('CLAUDE_STATUSLINE_IMAGE', 'auto').lower() == 'off':
        return 'ansi', '', 0
    if os.environ.get('TMUX') and os.environ.get('TMUX_PANE'):
        pane = os.environ['TMUX_PANE']
        info = graphics.tmux('display-message', '-p', '-t', pane, '#{pane_tty}|#{allow-passthrough}|#{session_id}')
        parts = info.split('|')
        if len(parts) == 3:
            pane_tty, passthrough, session = parts
            raw = graphics.tmux('list-clients', '-t', session, '-F',
                                '#{client_pid}|#{client_created}|#{client_termtype}|'
                                '#{client_termfeatures}|#{client_flags}|#{client_activity}')
            active = graphics.select_active_clients(graphics.parse_clients(raw))
            if passthrough in ('on', 'all') and pane_tty and active and all(
                    graphics.supports_kitty_cells(c[2]) for c in active):
                return 'kitty', pane_tty, 1
            if active and all('sixel' in c[3].split(',') for c in active):
                return 'sixel', '', 0
        return 'ansi', '', 0
    kind = graphics.terminal_kind()
    if kind in ('rex', 'ghostty', 'kitty') or (
            kind == 'iterm.app' and graphics.supports_kitty_cells('iterm2 ' + graphics.terminal_version())):
        tty = statusline.terminal_path()
        if tty:
            return 'kitty', tty, 0
    if kind == 'windowsterminal':
        return 'sixel', '', 0
    return 'ansi', '', 0


def _delete_preview_images(tty, wrap, count):
    if not tty or count <= 0:
        return
    import portable_images as graphics
    import statusline
    payload = b''.join(
        graphics.wrap(f'\x1b_Ga=d,d=I,i={PREVIEW_ID_BASE + idx},q=2\x1b\\'.encode(), wrap)
        for idx in range(1, count + 1)
    )
    statusline._write_tty_bounded(tty, payload, timeout=0.2)


def fzf_preview(state_path, cast_key):
    """Render live layout bar + actual 5-line statusline with real Kitty/SIXEL image."""
    import portable_images as graphics
    import statusline
    state = json.loads(Path(state_path).read_text(encoding='utf-8'))
    target = state['targets'][state['target_idx']]
    style = state['style']
    keys = state.get('keys') or [SHUFFLE_KEY, 'random', *config.catalog()]
    is_shuffle = cast_key == SHUFFLE_KEY
    cast = cast_key if cast_key in (*config.catalog(), 'random') else state['cast']
    preview_cast = 'nba' if (is_shuffle or cast == 'random') else cast
    preview_style = 'scoreboard' if is_shuffle else (style if style != 'random' else 'mecha')
    preview_mode = state.get('preview_mode', 'ansi')
    preview_tty = state.get('preview_tty', '')
    preview_wrap = int(state.get('preview_wrap', 0))

    cols = max(84, min(130, int(os.environ.get('FZF_PREVIEW_COLUMNS') or 116)))
    os.environ.update({
        'AGENT_THEME_CAST': preview_cast,
        'AGENT_THEME_STYLE': preview_style,
        'AGENT_THEME_ROTATION': 'activity',
        'CLAUDE_STATUSLINE_CAST': preview_cast,
        'CLAUDE_STATUSLINE_STYLE': preview_style,
        'COPILOT_STATUSLINE_CAST': preview_cast,
        'COPILOT_STATUSLINE_STYLE': preview_style,
        'AGY_STATUSLINE_CAST': preview_cast,
        'AGY_STATUSLINE_STYLE': preview_style,
        'CLAUDE_STATUSLINE_IMAGE': 'off',
        'COLUMNS': str(cols),
        'LINES': '30',
        'NO_COLOR': '',
        'TERM': 'xterm-256color',
    })
    agent = 'codex' if target['agent'] == 'all' else target['agent']
    preview_now = 1796000000
    data = {
        'session_id': f'preview-{preview_cast}-{preview_style}',
        'cwd': str(Path.cwd()),
        'model': {'display_name': 'gpt-6.2-sol' if agent != 'claude' else 'Opus 5.5'},
        'effort_level': 'high',
        'context_window': {'context_window_size': 828000, 'used_percentage': 54},
        'rate_limits': {
            'five_hour': {'used_percentage': 28, 'resets_at': preview_now + 9500},
            'seven_day': {'used_percentage': 41, 'resets_at': preview_now + 430000},
        } if agent == 'codex' else {},
        'prompt_cache': {'hit_ratio': 0.94},
        'cost': {'total_cost_usd': 4.20, 'total_duration_ms': 1800000},
        'permission_mode': 'on-request',
        'service_tier': 'priority',
        '_agent': agent,
        '_activity_state': 'WORKING',
        '_cast_state': 'power',
        '_tokens_per_second': 46.8,
        '_speed_label': 'AVG' if agent == 'codex' else 'API',
        '_text_panel_only': True,
        '_image_protocol': '',
        '_theme_register': False,
    }
    panel_rows = statusline.render(data, now=preview_now).splitlines()[:5]
    png_path = statusline.PORTRAIT[1] if len(statusline.PORTRAIT) >= 2 else None

    if is_shuffle:
        running_count = len(sessions.records())
        print(f"\x1b[1;38;2;255;199;44m🎲 一键全部随机更新\x1b[0m  \x1b[38;2;148;163;184m回车立刻为 {running_count} 个运行中会话 + 默认配置各抽一套不重样的角色与布局\x1b[0m")
        print(_style_strip(preview_style))
    else:
        target_badge = f"\x1b[1;38;2;134;239;172m{target['label']}\x1b[0m"
        random_note = ' \x1b[38;2;148;163;184m(random preview)\x1b[0m' if 'random' in (cast, style) else ''
        print(f"\x1b[38;2;122;134;156mSCOPE\x1b[0m {target_badge}{random_note}  \x1b[38;2;122;134;156m· 回车后可选择应用全部或单个会话\x1b[0m")
        print(_style_strip(style))

    avatar_rows = None
    if preview_mode == 'kitty' and preview_tty and png_path and Path(png_path).is_file():
        cast_idx = (keys.index(preview_cast) + 1) if preview_cast in keys else 1
        image_id = PREVIEW_ID_BASE + cast_idx
        delete = graphics.wrap(f'\x1b_Ga=d,d=I,i={image_id},q=2\x1b\\'.encode(), preview_wrap)
        payload = delete + statusline.kitty_payload(image_id, [Path(png_path)], [100], preview_wrap)
        if statusline._write_tty_bounded(preview_tty, payload, timeout=0.25):
            avatar_rows = statusline.kitty_slot_rows(image_id)
    elif preview_mode == 'sixel' and png_path:
        six_path = Path(png_path).with_suffix('.six')
        if six_path.is_file():
            sys.stdout.flush()
            sys.stdout.buffer.write(six_path.read_bytes() + b'\n')
            sys.stdout.buffer.flush()
            for row in panel_rows:
                print(row)
            return

    if avatar_rows is None and png_path:
        ans_path = Path(png_path).with_suffix('.ans')
        if ans_path.is_file():
            try:
                avatar_rows = ans_path.read_text(encoding='utf-8').splitlines()[:5]
            except OSError:
                avatar_rows = None

    if avatar_rows and len(avatar_rows) >= len(panel_rows):
        for i, row in enumerate(panel_rows):
            print(f'{avatar_rows[i]}  {row}')
    else:
        for row in panel_rows:
            print(row)


def fzf_action(state_path, operation, cast_key=''):
    """Update picker state (and optionally live-apply) during FZF browsing."""
    path = Path(state_path)
    state = json.loads(path.read_text(encoding='utf-8'))
    styles = state['styles']
    if operation == 'focus':
        if cast_key in (*config.catalog(), 'random', SHUFFLE_KEY):
            state['cast'] = cast_key
    elif operation == 'style-next':
        state['style_idx'] = (state['style_idx'] + 1) % len(styles)
        state['style'] = styles[state['style_idx']]
    elif operation == 'style-prev':
        state['style_idx'] = (state['style_idx'] - 1) % len(styles)
        state['style'] = styles[state['style_idx']]
    elif operation == 'target-next':
        state['target_idx'] = (state['target_idx'] + 1) % len(state['targets'])
    elif operation == 'random':
        keys = state.get('keys') or [SHUFFLE_KEY, 'random', *config.catalog()]
        concrete = [idx for idx, key in enumerate(keys, 1) if key not in ('random', SHUFFLE_KEY)]
        pick_pos = random.choice(concrete) if concrete else 1
        state['cast'] = keys[pick_pos - 1]
        state['style_idx'] = random.randrange(len(config.STYLES))
        state['style'] = styles[state['style_idx']]
        path.write_text(json.dumps(state, ensure_ascii=False), encoding='utf-8')
        if state.get('live_apply', True):
            _apply_state(state)
        print(f'pos({pick_pos})+refresh-preview')
        return
    else:
        return
    path.write_text(json.dumps(state, ensure_ascii=False), encoding='utf-8')
    if state.get('live_apply', True) and state['cast'] != SHUFFLE_KEY:
        _apply_state(state)


def _format_target_rows():
    """Build FZF rows for choosing Apply All, Shuffle All, or a single session."""
    cwd = ''
    try:
        cwd = str(Path.cwd().resolve())
    except OSError:
        pass
    running = sessions.records()

    def _matches_cwd(row):
        raw = row.get('cwd', '')
        if not cwd or not raw:
            return False
        try:
            return str(Path(raw).expanduser().resolve()) == cwd
        except OSError:
            return False

    ordered = sorted(running, key=lambda r: (0 if _matches_cwd(r) else 1, r.get('agent', ''), r.get('session_id', '')))
    items = [
        {'id': 'all', 'kind': 'all', 'agent': 'all', 'session_id': None, 'aliases': [], 'label': 'All clients'},
        {'id': 'shuffle', 'kind': 'shuffle', 'agent': 'all', 'session_id': None, 'aliases': [], 'label': 'Shuffle all'},
    ]
    rows = [
        '0\t\x1b[1;38;2;134;239;172m✦ 应用到所有 (All clients)\x1b[0m  \x1b[38;2;148;163;184m· 同步覆盖全部当前会话与默认配置 [直接回车]\x1b[0m',
        '1\t\x1b[1;38;2;255;199;44m🎲 一键全部随机更新 (Shuffle All)\x1b[0m  \x1b[38;2;148;163;184m· 给每个运行中会话各抽一套不重样的角色+布局\x1b[0m',
    ]
    for row in ordered:
        idx = len(items)
        proj = Path(row.get('cwd', '')).name or row.get('cwd', '')
        choice = row.get('choices', {})
        cur = f"{choice.get('cast', '?')}/{choice.get('style', '?')}"
        here = '\x1b[1;38;2;114;200;255m[当前目录]\x1b[0m ' if _matches_cwd(row) else ''
        label = f"Session {row['agent']}:{row['session_id'][:10]}" + (f' ({printable(proj)})' if proj else '')
        items.append({
            'id': f'session:{idx}',
            'kind': 'session',
            'agent': row['agent'],
            'session_id': row['session_id'],
            'aliases': list(row.get('aliases', ())),
            'label': label,
        })
        rows.append(
            f"{idx}\t\x1b[38;2;114;200;255m●\x1b[0m {here}\x1b[1m{row['agent']:<7}\x1b[0m "
            f"{printable(proj):<22} \x1b[38;2;122;134;156m{row['session_id'][:12]}  [{cur}]\x1b[0m"
        )
    for agent in config.AGENTS:
        idx = len(items)
        items.append({'id': f'agent:{agent}', 'kind': 'agent', 'agent': agent, 'session_id': None, 'aliases': [],
                      'label': f'{agent.capitalize()} defaults'})
        rows.append(f'{idx}\t\x1b[38;2;148;163;184m▸\x1b[0m 仅 {agent.capitalize()} 默认配置 ({agent} defaults)')
    return rows, items


def _choose_apply_target(cast, style, popup=False):
    """Prompt with a sleek compact FZF picker: Apply All, Shuffle All, or a single session."""
    rows, items = _format_target_rows()
    cmd = [
        'fzf',
        '--ansi',
        '--no-sort',
        '--layout=reverse',
        '--border=rounded',
        '--delimiter=\t',
        '--with-nth=2..',
        f'--prompt=Apply {cast} · {style} ❯ ',
        '--pointer=▸',
        '--header=选择生效范围：直接回车应用到所有 · 上下选择单个 session · Esc 取消',
    ]
    if popup and os.environ.get('TMUX'):
        cmd.append('--tmux=center,85%,16')
    else:
        cmd.append('--height=15')
    result = subprocess.run(cmd, input='\n'.join(rows), stdout=subprocess.PIPE, text=True)
    if result.returncode != 0:
        return None
    picked = result.stdout.strip().split('\t', 1)[0]
    if picked.isdigit() and 0 <= int(picked) < len(items):
        return items[int(picked)]
    return None


def use_fzf(no_fzf=False):
    return (not no_fzf
            and not os.environ.get('AGENT_THEME_NO_FZF')
            and sys.stdin.isatty() and sys.stdout.isatty()
            and bool(shutil.which('fzf')))


def fzf_interactive(initial_agent='all', initial_session=None, popup=False):
    """FZF studio: Up/Down previews casts, Left/Right previews layouts, Enter picks scope, Ctrl-A shuffles all."""
    config.load_preferences(strict=True)
    prefs_path = config.preferences_path()
    had_prefs = prefs_path.exists()
    original_text = prefs_path.read_text(encoding='utf-8') if had_prefs else None

    targets, target_idx = _target_choices(initial_agent, initial_session)
    current_cast, current_style = _current_selection(targets[target_idx])
    styles = [*config.STYLES, 'random']
    style_idx = styles.index(current_style) if current_style in styles else 0
    rows, keys = _format_cast_rows()
    initial_pos = (keys.index(current_cast) + 1) if current_cast in keys else 2
    preview_mode, preview_tty, preview_wrap = _detect_preview_graphics()
    preview_lines = 14 if preview_mode == 'sixel' else 9

    script = str(Path(__file__).resolve())
    py = sys.executable

    with tempfile.TemporaryDirectory(prefix='agent-theme-fzf-') as tmp:
        state_file = Path(tmp)/'state.json'
        state_file.write_text(json.dumps({
            'targets': targets,
            'target_idx': target_idx,
            'cast': current_cast,
            'style': styles[style_idx],
            'styles': styles,
            'style_idx': style_idx,
            'keys': keys,
            'had_prefs': had_prefs,
            'original_text': original_text,
            'live_apply': False,
            'preview_mode': preview_mode,
            'preview_tty': preview_tty,
            'preview_wrap': preview_wrap,
        }, ensure_ascii=False), encoding='utf-8')
        state_q = shlex.quote(str(state_file))
        py_q = shlex.quote(py)
        script_q = shlex.quote(script)

        cmd = [
            'fzf',
            '--ansi',
            '--no-sort',
            '--layout=reverse',
            '--border=rounded',
            '--delimiter=\t',
            '--with-nth=2..',
            '--expect=ctrl-a',
            '--prompt=Theme ❯ ',
            '--pointer=▸',
            '--header=↑↓ 切换角色  ·  ←→/Tab 切换布局  ·  Ctrl-R 随机预览  ·  Ctrl-A 一键全部随机  ·  Enter 选范围  ·  Esc 取消',
            f'--preview-window=up:{preview_lines}:border-bottom:wrap',
            f'--preview={py_q} {script_q} _fzf-preview {state_q} {{1}}',
            f'--bind=load:pos({initial_pos})',
            f'--bind=focus:execute-silent({py_q} {script_q} _fzf-action {state_q} focus {{1}})',
            f'--bind=right:execute-silent({py_q} {script_q} _fzf-action {state_q} style-next)+refresh-preview',
            f'--bind=tab:execute-silent({py_q} {script_q} _fzf-action {state_q} style-next)+refresh-preview',
            f'--bind=left:execute-silent({py_q} {script_q} _fzf-action {state_q} style-prev)+refresh-preview',
            f'--bind=btab:execute-silent({py_q} {script_q} _fzf-action {state_q} style-prev)+refresh-preview',
            f'--bind=ctrl-r:transform({py_q} {script_q} _fzf-action {state_q} random)',
        ]
        if popup and os.environ.get('TMUX'):
            cmd.append('--tmux=center,90%,26')
        else:
            cmd.append('--height=26' if preview_mode == 'sixel' else '--height=24')

        try:
            result = subprocess.run(cmd, input='\n'.join(rows), stdout=subprocess.PIPE, text=True)
        finally:
            if preview_mode == 'kitty' and preview_tty:
                _delete_preview_images(preview_tty, preview_wrap, len(keys))
        if result.returncode != 0:
            _restore_snapshot(prefs_path, had_prefs, original_text)
            print('Cancelled.')
            return

        out_lines = result.stdout.splitlines()
        pressed_key = out_lines[0].strip() if out_lines else ''
        selected_line = out_lines[1] if len(out_lines) > 1 else ''
        selected_cast = selected_line.split('\t', 1)[0].strip() if selected_line else ''
        final_state = json.loads(state_file.read_text(encoding='utf-8'))
        chosen_cast = selected_cast if selected_cast in (*config.catalog(), 'random', SHUFFLE_KEY) else final_state['cast']
        chosen_style = final_state['style']

        if pressed_key == 'ctrl-a' or chosen_cast == SHUFFLE_KEY:
            shuffle_all()
            return

        if initial_session is not None:
            config.save_selection(
                initial_session['agent'],
                cast=chosen_cast,
                style=chosen_style,
                session_id=initial_session['session_id'],
                session_aliases=initial_session.get('aliases', ()),
            )
            print(f"Saved [{initial_session['agent']}:{initial_session['session_id']}]: cast={chosen_cast}  style={chosen_style}")
            return

        target = _choose_apply_target(chosen_cast, chosen_style, popup=popup)
        if target is None:
            _restore_snapshot(prefs_path, had_prefs, original_text)
            print('Cancelled.')
            return
        if target['kind'] == 'shuffle':
            shuffle_all()
            return
        if target['kind'] == 'all':
            config.save_selection('all', cast=chosen_cast, style=chosen_style, clear_sessions=True)
            print(f'Saved [All clients + cleared session overrides]: cast={chosen_cast}  style={chosen_style}')
            return
        config.save_selection(
            target['agent'],
            cast=chosen_cast,
            style=chosen_style,
            session_id=target.get('session_id'),
            session_aliases=target.get('aliases', ()),
        )
        print(f"Saved [{target['label']}]: cast={chosen_cast}  style={chosen_style}")


def step_selection(direction, what='cast', agent='all', target=None):
    """Cycle character and/or layout by +1/-1 without opening a menu."""
    scope_agent = target['agent'] if target else agent
    ref_agent = 'codex' if scope_agent == 'all' else scope_agent
    eff = config.effective_preferences(
        ref_agent,
        session_id=target['session_id'] if target else None,
        session_aliases=target.get('aliases', ()) if target else (),
    )
    new_cast = new_style = None
    if what in ('cast', 'both'):
        casts = list(config.catalog())
        idx = casts.index(eff['cast']) if eff['cast'] in casts else (-1 if direction > 0 else 0)
        new_cast = casts[(idx + direction) % len(casts)]
    if what in ('style', 'both'):
        styles = list(config.STYLES)
        idx = styles.index(eff['style']) if eff['style'] in styles else (-1 if direction > 0 else 0)
        new_style = styles[(idx + direction) % len(styles)]
    config.save_selection(
        scope_agent,
        cast=new_cast,
        style=new_style,
        session_id=target['session_id'] if target else None,
        session_aliases=target.get('aliases', ()) if target else (),
    )
    show(target)


def menu_choice(title, choices, default=None):
    print('\n'+title)
    for index, (value, label) in enumerate(choices, 1):
        print(f'  {index}. {label}')
    while True:
        reply = input('Choose a number (Enter keeps the current value): ').strip()
        if not reply: return default
        if reply.isdigit() and 1 <= int(reply) <= len(choices):
            return choices[int(reply)-1][0]
        print('Please choose a listed number.')


def interactive():
    show()
    choices = [('all', 'All client defaults'), ('codex', 'Codex defaults'), ('claude', 'Claude defaults')]
    choices += [(row, printable(f"Session {row['agent']}:{row['session_id']} · {row.get('cwd', '')}"))
                for row in sessions.records()]
    choices.append(('copilot', 'Copilot defaults'))
    choices.append(('agy', 'Antigravity CLI (agy) defaults'))
    selected = menu_choice('Apply to (default: all client defaults)', choices, 'all')
    target = selected if isinstance(selected, dict) else None
    agent = target['agent'] if target else selected
    cast = menu_choice('Character', [('random', 'Random per session')]+
                       [(key, f"{key} · {spec.get('name', key)}") for key, spec in config.catalog().items()])
    style = menu_choice('Layout', [('random', 'Random per session')]+[(key, key) for key in config.STYLES])
    if cast is None and style is None:
        print('No changes.')
        return
    config.save_selection(agent, cast, style, session_id=target['session_id'] if target else None,
                          session_aliases=target.get('aliases', ()) if target else ())
    print('Saved. Running status lines use the selection on their next refresh.')
    show(target)


def main():
    if len(sys.argv) >= 3 and sys.argv[1] == '_fzf-preview':
        fzf_preview(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else '')
        return
    if len(sys.argv) >= 4 and sys.argv[1] == '_fzf-action':
        fzf_action(sys.argv[2], sys.argv[3], sys.argv[4] if len(sys.argv) > 4 else '')
        return
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--no-fzf', action='store_true', help='Use the numbered menu instead of FZF')
    parser.add_argument('--popup', action='store_true', help='Open the FZF picker inside a tmux popup')
    commands = parser.add_subparsers(dest='command')
    commands.add_parser('list', help='List available characters and layouts')
    inspect = commands.add_parser('show', help='Show client defaults or a session override')
    inspect.add_argument('--session', help='Session ID or unique prefix')
    inspect.add_argument('--agent', choices=('all', *config.AGENTS), default='all')
    listing = commands.add_parser('sessions', help='List sessions recently observed by a theme renderer')
    listing.add_argument('--agent', choices=('all', *config.AGENTS), default='all')
    listing.add_argument('--all', action='store_true', help='Include entries older than two minutes')
    listing.add_argument('--json', action='store_true')
    commands.add_parser('refresh', help='Refresh HUD renderers and attach to running tmux Copilot sessions')
    commands.add_parser('shuffle', help='Assign fresh distinct random characters and layouts to all running sessions')
    for direction_cmd, help_text in (('next', 'Step to the next character or layout'),
                                     ('prev', 'Step to the previous character or layout')):
        stepper = commands.add_parser(direction_cmd, help=help_text)
        stepper.add_argument('--what', choices=('cast', 'style', 'both'), default='cast')
        stepper.add_argument('--style', action='store_true', help='Shortcut for --what style')
        stepper.add_argument('--agent', choices=('all', *config.AGENTS), default='all')
        stepper.add_argument('--session', help='Target only this session; accepts a unique prefix')
    select = commands.add_parser('set', help='Save choices for both agents or one agent')
    select.add_argument('--cast', choices=(*config.catalog(), 'random'))
    select.add_argument('--style', choices=(*config.STYLES, 'random'))
    select.add_argument('--rotation', choices=('cycle', 'activity'), help='Cycle artwork or follow actual activity')
    select.add_argument('--interval', type=int, help='Seconds per artwork, 10–3600 (default: 30)')
    select.add_argument('--agent', choices=('all', *config.AGENTS), default='all')
    select.add_argument('--session', help='Target only this session; accepts a unique prefix')
    reset = commands.add_parser('reset', help='Clear saved choices; environment overrides remain active')
    reset.add_argument('--agent', choices=('all', *config.AGENTS), default='all')
    reset.add_argument('--session', help='Remove only this session override, restoring its inherited choices')
    args = parser.parse_args()
    try:
        if args.command is None:
            if use_fzf(args.no_fzf): fzf_interactive(popup=args.popup)
            elif sys.stdin.isatty(): interactive()
            else: parser.print_help()
        elif args.command == 'list':
            print('Characters (random = stable per session):')
            for key, spec in config.catalog().items(): print(f"  {key:10} {spec.get('name', key)}")
            print('Layouts: '+', '.join((*config.STYLES, 'random')))
        elif args.command == 'sessions': show_sessions(args.agent, args.all, args.json)
        elif args.command == 'refresh':
            import theme_refresh
            count = theme_refresh.refresh()
            import copilot_attach
            attached = copilot_attach.attach_running()
            print(f'Refreshed {count} HUD renderer(s); attached {attached} Copilot HUD(s). Agent tasks remain running.')
        elif args.command == 'shuffle':
            shuffle_all()
        elif args.command == 'show':
            show(sessions.resolve(args.session, args.agent) if args.session is not None else None)
        elif args.command in ('next', 'prev'):
            target = sessions.resolve(args.session, args.agent) if args.session is not None else None
            what = 'style' if args.style else args.what
            step_selection(1 if args.command == 'next' else -1, what=what, agent=args.agent, target=target)
        else:
            target = sessions.resolve(args.session, args.agent) if args.session is not None else None
            config.save_selection(target['agent'] if target else args.agent,
                                  getattr(args, 'cast', None), getattr(args, 'style', None),
                                  reset=args.command == 'reset', session_id=target['session_id'] if target else None,
                                  session_aliases=target.get('aliases', ()) if target else (),
                                  rotation=getattr(args, 'rotation', None), interval=getattr(args, 'interval', None))
            print('Saved. Running status lines use the selection on their next refresh.')
            show(target)
    except (OSError, ValueError) as error:
        parser.exit(1, str(error)+'\n')
    except (EOFError, KeyboardInterrupt):
        parser.exit(130, '\nCancelled.\n')


if __name__ == '__main__': main()
