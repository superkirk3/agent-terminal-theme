#!/usr/bin/env python3
"""Install the theme without replacing either CLI or uploading local settings."""
import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile

SOURCE = Path(__file__).resolve().parent
REFRESH_SECONDS = 5  # the CLI also refreshes by itself on every message and tool call
RUNTIME = ('lazy_modules.py', 'theme_config.py', 'theme_sessions.py', 'theme_refresh.py', 'theme.py', 'windows_paste.py', 'windows-paste.zsh', 'statusline.py', 'statusline_core.py', 'signature_layouts.py', 'avatar_animator.py', 'codex-launch.py', 'codex-hud.py', 'codex-pane.py',
           'copilot-launch.py', 'copilot_attach.py', 'copilot_hud_status.py',
           'codex_hud_status.py', 'portable_images.py', 'sixel_frames.py',
           'native_avatar.py', 'native_hud.py', 'shell.sh', 'cast.json',
           'naruto-quotes.json', 'naruto-sprites.json')
BEGIN = '# >>> agent-terminal-theme >>>'
END = '# <<< agent-terminal-theme <<<'


def private_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile('w', dir=path.parent, prefix='.'+path.name+'.',
                                     encoding='utf-8', delete=False) as file:
        temporary = Path(file.name)
        json.dump(value, file, indent=2, ensure_ascii=False)
        file.write('\n')
    temporary.replace(path)
    path.chmod(0o600)


def load_manifest(home):
    path = home/'.local/state/agent-theme/install.json'
    try: return json.loads(path.read_text())
    except FileNotFoundError: return {}


def discover_codex(home, explicit=None, previous=None):
    candidates = []
    if explicit:
        candidates.append(Path(explicit).expanduser().absolute())
    else:
        if previous: candidates.append(Path(previous))
        candidates.extend((home/'.codex/packages/standalone/current/bin/codex',
                           home/'.local/bin/codex-real'))
        candidates.extend(Path(part)/'codex' for part in os.get_exec_path() if part)
    target = home/'.local/share/agent-theme'
    for candidate in candidates:
        if not candidate.is_file() or not os.access(candidate, os.X_OK): continue
        resolved = candidate.resolve()
        if resolved.is_relative_to(target.resolve()) or resolved.name.lower().endswith('.exe'): continue
        with candidate.open('rb') as file: header = file.read(300)
        if b'Agent theme Codex launcher' in header: continue
        if b'node.exe' in header: continue
        # Preserve package-manager/standalone symlinks so CLI updates still work.
        return str(candidate.absolute())
    raise RuntimeError('Linux/macOS Codex executable not found. Install Codex first or pass --codex-bin PATH.')


def backup_file(path, backup, label):
    if not path.exists(): return
    backup.mkdir(parents=True, exist_ok=True, mode=0o700)
    saved = backup/label
    shutil.copy2(path, saved)
    saved.chmod(0o600)


def discover_copilot(home, explicit=None, previous=None):
    candidates = ([Path(explicit).expanduser().absolute()] if explicit else
                  ([Path(previous)] if previous else []) + [home/'.local/bin/copilot'] +
                  [Path(part)/'copilot' for part in os.get_exec_path() if part])
    target = (home/'.local/share/agent-theme').resolve()
    for path in candidates:
        if not path.is_file() or not os.access(path, os.X_OK): continue
        if path.resolve().is_relative_to(target) or path.suffix.lower() == '.exe': continue
        with path.open('rb') as stream: header = stream.read(300)
        if b'Agent theme Copilot launcher' in header or b'node.exe' in header: continue
        return str(path.absolute())
    raise RuntimeError('Linux/macOS Copilot CLI not found. Install it first or pass --copilot-bin PATH.')


def install(args, home=None):
    home = home or Path.home()
    copilot = getattr(args, 'copilot', False)
    agy = getattr(args, 'agy', False)
    if os.name != 'posix' and (args.codex or copilot):
        raise RuntimeError('Codex and Copilot HUDs require macOS or WSL. Use --agy or --claude on native Windows.')
    if sys.version_info < (3, 11): raise RuntimeError('Python 3.11 or newer is required.')
    target = home/'.local/share/agent-theme'
    state = home/'.local/state/agent-theme'
    manifest = load_manifest(home)
    manifest.setdefault('version', 1)
    manifest.setdefault('components', [])
    real = None
    real_copilot = None
    if copilot:
        if not shutil.which('tmux'): raise RuntimeError('tmux is required for the Copilot HUD.')
        real_copilot = discover_copilot(home, getattr(args, 'copilot_bin', None), manifest.get('real_copilot'))
    if args.codex:
        if not shutil.which('tmux'): raise RuntimeError('tmux is required for the Codex HUD.')
        real = discover_codex(home, args.codex_bin, manifest.get('real_codex'))
    shell = args.shell
    if os.name != 'posix':
        shell = 'none'
    elif shell == 'auto':
        shell = Path(os.environ.get('SHELL', '/bin/bash')).name
    if shell not in ('bash', 'zsh', 'none'):
        raise RuntimeError('Choose --shell bash, --shell zsh, or --shell none.')
    settings = home/'.claude/settings.json'
    data = json.loads(settings.read_text()) if args.claude and settings.exists() else {}
    if not isinstance(data, dict): raise RuntimeError('Claude settings must contain a JSON object.')
    agy_settings = home/'.gemini/antigravity-cli/settings.json'
    agy_data = json.loads(agy_settings.read_text()) if agy and agy_settings.exists() else {}
    if not isinstance(agy_data, dict): raise RuntimeError('Antigravity CLI settings must contain a JSON object.')
    summary = {'target': str(target), 'codex': args.codex, 'claude': args.claude,
               'copilot': copilot, 'agy': agy, 'shell': shell, 'real_codex': real, 'real_copilot': real_copilot}
    if args.dry_run:
        print(json.dumps(summary, indent=2))
        return summary
    backup = state/'backups'/datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    state.chmod(0o700)
    target.mkdir(parents=True, exist_ok=True)
    if SOURCE.resolve() != target.resolve():
        for name in RUNTIME: shutil.copy2(SOURCE/name, target/name)
        shutil.copytree(SOURCE/'assets', target/'assets', dirs_exist_ok=True)
    manifest['target'] = str(target)
    (target/'bin').mkdir(exist_ok=True)
    switcher = target/'bin/agent-theme'
    shutil.copy2(SOURCE/'theme.py', switcher)
    switcher.chmod(0o755)
    if args.codex:
        wrapper = target/'bin/codex'
        shutil.copy2(SOURCE/'codex-launch.py', wrapper)
        wrapper.chmod(0o755)
        manifest['real_codex'] = real
        if 'codex' not in manifest['components']: manifest['components'].append('codex')
    if copilot:
        wrapper = target/'bin/copilot'
        shutil.copy2(SOURCE/'copilot-launch.py', wrapper)
        wrapper.chmod(0o755)
        manifest['real_copilot'] = real_copilot
        if 'copilot' not in manifest['components']: manifest['components'].append('copilot')
    if shell != 'none':
        startup = Path(args.shell_file).expanduser().absolute() if args.shell_file else home/('.'+shell+'rc')
        text = startup.read_text() if startup.exists() else ''
        if BEGIN not in text:
            backup_file(startup, backup, 'shellrc')
            startup.parent.mkdir(parents=True, exist_ok=True)
            text += ('\n'+BEGIN+'\n'
                     '[ ! -r "$HOME/.local/share/agent-theme/shell.sh" ] || '
                     '. "$HOME/.local/share/agent-theme/shell.sh"\n'+END+'\n')
            startup.write_text(text)
        manifest['shell_file'] = str(startup)
    if args.claude:
        if 'claude' not in manifest['components']:
            manifest['claude_had_statusline'] = 'statusLine' in data
            manifest['claude_previous_statusline'] = data.get('statusLine')
            manifest['components'].append('claude')
        backup_file(settings, backup, 'claude-settings.json')
        command = (subprocess.list2cmdline([sys.executable, str(target/'statusline.py')])
                   if os.name == 'nt' else shlex.join([sys.executable, str(target/'statusline.py')]))
        data['statusLine'] = {'type': 'command', 'command': command,
                              'refreshInterval': max(1, getattr(args, 'refresh_interval', None) or REFRESH_SECONDS)}
        private_json(settings, data)
        manifest['claude_installed_statusline'] = data['statusLine']
    if agy:
        if 'agy' not in manifest['components']:
            manifest['agy_had_statusline'] = 'statusLine' in agy_data
            manifest['agy_previous_statusline'] = agy_data.get('statusLine')
            manifest['components'].append('agy')
        backup_file(agy_settings, backup, 'agy-settings.json')
        command = (subprocess.list2cmdline([sys.executable, str(target/'statusline.py')])
                   if os.name == 'nt' else shlex.join([sys.executable, str(target/'statusline.py')]))
        agy_data['statusLine'] = {'type': 'command', 'command': command, 'enabled': True}
        private_json(agy_settings, agy_data)
        manifest['agy_installed_statusline'] = agy_data['statusLine']
    manifest['last_backup'] = str(backup)
    private_json(state/'install.json', manifest)
    print('Theme installed:', target)
    if args.codex:
        print('Original Codex:', real)
    print('Open a new shell, or run: . "$HOME/.local/share/agent-theme/shell.sh"')
    print('Switch characters and layouts with: agent-theme')
    if args.claude: print('Claude: start or resume normally; existing settings were merged.')
    if agy: print('Antigravity CLI (agy): start or resume normally; existing settings were merged.')
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--codex', action='store_true', help='Install the Codex HUD entry point')
    parser.add_argument('--claude', action='store_true', help='Set Claude Code statusLine')
    parser.add_argument('--copilot', action='store_true', help='Install the GitHub Copilot CLI tmux HUD')
    parser.add_argument('--agy', action='store_true', help='Set Antigravity CLI (agy) statusLine')
    parser.add_argument('--refresh-interval', type=int, metavar='SECONDS',
                        help=f'Claude status line refresh period (default {REFRESH_SECONDS}; lower uses more CPU)')
    parser.add_argument('--codex-bin', help='Path to an existing Linux/macOS Codex executable')
    parser.add_argument('--copilot-bin', help='Path to an existing Linux/macOS Copilot CLI executable')
    parser.add_argument('--shell', choices=('auto', 'bash', 'zsh', 'none'), default='auto')
    parser.add_argument('--shell-file', help='Optional shell startup file override')
    parser.add_argument('--dry-run', action='store_true', help='Show planned changes without writing files')
    args = parser.parse_args()
    if not (args.codex or args.claude or args.copilot or args.agy): parser.error('Choose --codex, --claude, --copilot and/or --agy.')
    try: install(args)
    except (OSError, ValueError, RuntimeError) as error:
        parser.exit(1, str(error)+'\n')


if __name__ == '__main__': main()
