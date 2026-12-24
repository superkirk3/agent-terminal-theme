"""Kitty uploads must not move a tmux client cursor or place floating images."""
import argparse
import importlib.util
import os
import re
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
spec = importlib.util.spec_from_file_location('mac_panel', ROOT/'codex-pane.py')
panel = importlib.util.module_from_spec(spec)
spec.loader.exec_module(panel)


class MacAvatarTest(unittest.TestCase):
    def test_state_changes_and_renderer_restart_keep_one_virtual_image(self):
        live, frames = set(), {}

        def consume(raw):
            for match in re.finditer(rb'\x1b_G([^;\x1b]*)(?:;[^\x1b]*)?\x1b\\', raw):
                fields = dict(item.split(b'=', 1) for item in match[1].split(b',') if b'=' in item)
                action, image = fields.get(b'a'), fields.get(b'i')
                if action == b'd':
                    self.assertEqual(fields[b'd'], b'I')
                    live.discard(image)
                    frames.pop(image, None)
                elif action == b't':
                    frames[image] = 1
                elif action == b'f':
                    frames[image] += 1
                elif action == b'p':
                    self.assertEqual(fields[b'U'], b'1')
                    live.add(image)
            self.assertNotIn(b'\x1b[', raw)

        first = panel.KittyAvatar('first-hud', 'outer:%1')
        consume(first.draw('goku/idle', 0))
        consume(first.draw('luffy/tool', 0))
        self.assertEqual(len(live), 1)
        self.assertEqual(frames[str(first.image_id).encode()], len(panel.theme.animation('luffy/tool')[0]))
        replacement = panel.KittyAvatar('replacement-hud', 'outer:%1')
        neighbor = panel.KittyAvatar('neighbor-hud', 'outer:%2')
        self.assertEqual(first.image_id, replacement.image_id)
        self.assertNotEqual(first.image_id, neighbor.image_id)
        consume(replacement.draw('naruto/think', 0))
        self.assertEqual(len(live), 1)
        consume(replacement.hide(0))
        self.assertEqual(live, set())
        self.assertEqual(replacement.hide(0), b'')

    def test_nested_tmux_wraps_each_graphics_packet_separately(self):
        frames, gaps = panel.theme.animation('luffy/tool')
        raw = panel.theme.kitty_payload(42, frames, gaps, 0)
        packets = re.findall(rb'\x1b_G[^\x1b]*\x1b\\', raw)
        self.assertGreater(len(packets), 1)
        self.assertEqual(panel.theme.kitty_payload(42, frames, gaps, 2),
                         b''.join(panel.graphics.wrap(packet, 2) for packet in packets))

    def test_nested_hud_requires_both_windows_visible_and_respects_zoom(self):
        args = argparse.Namespace(outer_socket='/tmp/outer', outer_pane='%5')
        def check(inner, outer):
            with patch.dict(os.environ, {'TMUX_PANE': '%1'}), \
                 patch.object(panel.graphics, 'tmux', side_effect=lambda *a, socket=None: outer if socket else inner):
                return panel.graphics_visible(args)
        self.assertTrue(check('1|0|0|1', '1|0|1|1'))
        self.assertFalse(check('1|0|0|1', '0|0|1|1'))
        self.assertFalse(check('1|1|0|1', '1|0|1|1'))
        self.assertFalse(check('1|0|0|0', '1|0|1|1'))

    def test_kitty_slot_rows_include_explicit_third_diacritic_and_default_placement(self):
        image_id = 0x29533e
        rows = panel.theme.kitty_slot_rows(image_id)
        self.assertEqual(len(rows), 5)
        expected_prefix = f'\x1b[38;2;41;83;62m\U0010eeee{chr(0x0305)}{chr(0x0305)}{chr(0x0305)}'
        self.assertTrue(rows[0].startswith(expected_prefix))
        frames, gaps = panel.theme.animation('luffy/idle')
        raw = panel.theme.kitty_payload(image_id, frames, gaps, 0)
        self.assertIn(f'a=p,U=1,i={image_id},c=10,r=5,q=2'.encode(), raw)
        self.assertNotIn(b',p=1,', raw)

    def test_non_tmux_terminal_detection_and_empty_xtversion_fallback(self):
        clean = {k: v for k, v in os.environ.items() if k not in (
            'TMUX', 'TMUX_PANE', 'TERM_PROGRAM', 'TERM_PROGRAM_VERSION',
            'LC_TERMINAL', 'LC_TERMINAL_VERSION', 'ITERM_SESSION_ID',
            'REX_BLOCK', 'REX_SESSION', 'KITTY_WINDOW_ID', 'GHOSTTY_RESOURCES_DIR',
            'WEZTERM_PANE', 'WT_SESSION', 'AGENT_THEME_TERMINAL', 'AGENT_THEME_TERM_VERSION')}
        cases = [
            ({'REX_BLOCK': 'b1', 'TERM': 'xterm-256color'}, 'rex', True),
            ({'KITTY_WINDOW_ID': '1', 'TERM': 'xterm-kitty'}, 'kitty', True),
            ({'TERM': 'xterm-ghostty'}, 'ghostty', True),
            ({'LC_TERMINAL': 'iTerm2', 'LC_TERMINAL_VERSION': '3.7.9'}, 'iterm.app', True),
            ({'LC_TERMINAL': 'iTerm2', 'LC_TERMINAL_VERSION': '3.5.0'}, 'iterm.app', False),
        ]
        for extra, expected_kind, expected_kitty in cases:
            with patch.dict(os.environ, {**clean, **extra}, clear=True):
                self.assertEqual(panel.graphics.terminal_kind(), expected_kind)
                env = {'AGENT_THEME_TERMINAL': expected_kind,
                       'AGENT_THEME_TERM_VERSION': panel.graphics.terminal_version()}
                self.assertEqual(
                    panel.graphics.client_supports_kitty('', env, allow_env_fallback=True),
                    expected_kitty)
                # Explicit unsupported client must never be overridden by env fallback.
                self.assertFalse(
                    panel.graphics.client_supports_kitty('Windows Terminal', env, allow_env_fallback=True))

    def test_terminal_path_never_returns_generic_dev_tty(self):
        panel.theme._TTY_CACHE.clear()
        with patch.object(os, 'ttyname', return_value='/dev/tty'), \
             patch.object(panel.theme, '_linux_ancestor_tty', return_value=None), \
             patch.object(panel.theme.subprocess, 'run') as run_mock, \
             patch.object(Path, 'exists', lambda p: str(p) == '/dev/ttys042'):
            run_mock.return_value = argparse.Namespace(
                stdout=f'{os.getpid()} 9999 ??\n9999 1 ttys042\n')
            resolved = panel.theme.terminal_path()
        panel.theme._TTY_CACHE.clear()
        self.assertEqual(resolved, '/dev/ttys042')
        self.assertFalse(panel.theme._write_tty_bounded('/dev/tty', b'test'))

    def test_codex_hud_enables_truecolor_rgb_outside_tmux(self):
        hud_source = (ROOT / 'codex-hud.py').read_text(encoding='utf-8')
        self.assertIn('terminal-features', hud_source)
        self.assertIn('*:RGB', hud_source)
        self.assertIn('*256col*:Tc', hud_source)
        self.assertIn('allow-passthrough', hud_source)

    def test_redesigned_layouts_fit_widths_and_five_rows(self):
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            prefs = Path(folder) / 'preferences.json'
            data = {
                'session_id': 'layout-check',
                'cwd': str(ROOT),
                'model': {'display_name': 'Claude Opus 4.6'},
                'effort_level': 'high',
                'context_window': {'context_window_size': 200000, 'used_percentage': 54},
                'rate_limits': {'five_hour': {'used_percentage': 32, 'resets_at': 1000 + 7200},
                                'seven_day': {'used_percentage': 76, 'resets_at': 1000 + 200000}},
                'permission_mode': 'default',
                'service_tier': 'priority',
                '_agent': 'codex',
                '_activity_state': 'WORKING',
                '_cast_state': 'think',
                '_tokens_per_second': 38.4,
                '_text_panel_only': True,
                '_image_protocol': '',
                '_theme_register': False,
            }
            for cols in (72, 100, 140):
                for style in ('mecha', 'minimal', 'card', 'pill'):
                    with patch.dict(os.environ, {
                        'AGENT_THEME_PREFERENCES': str(prefs),
                        'AGENT_THEME_CAST': 'gojo',
                        'AGENT_THEME_STYLE': style,
                        'COLUMNS': str(cols),
                        'LINES': '30',
                        'TERM': 'xterm-256color',
                        'NO_COLOR': '',
                    }):
                        rendered = panel.theme.render(data, now=1000)
                        lines = rendered.splitlines()
                        self.assertEqual(len(lines), 5, f'{style}@{cols}')
                        for line in lines:
                            self.assertLessEqual(panel.theme.width(line), cols, f'{style}@{cols}')

    def test_git_info_disk_cache_avoids_repeated_subprocesses(self):
        panel.theme._GIT_CACHE.clear()
        first = panel.theme.git_info(str(ROOT))
        self.assertIsNotNone(first)
        panel.theme._GIT_CACHE.clear()
        with patch.object(panel.theme.subprocess, 'run', side_effect=AssertionError('git subprocess should be cached')):
            second = panel.theme.git_info(str(ROOT))
        self.assertEqual(second, first)

    def test_mecha_cache_label_has_spacing_before_gauge(self):
        payload = {
            'session_id': 'claude:cache-spacing',
            'cwd': str(ROOT),
            'model': {'display_name': 'Claude Opus 4.6'},
            'context_window': {'context_window_size': 1000000, 'used_percentage': 32},
            'prompt_cache': {'hit_ratio': 0.94},
            '_text_panel_only': True,
            '_image_protocol': '',
        }
        with patch.dict(os.environ, {'AGENT_THEME_STYLE': 'mecha', 'AGENT_THEME_CAST': 'luffy',
                                     'CLAUDE_STATUSLINE_STYLE': '', 'CLAUDE_STATUSLINE_CAST': '',
                                     'COLUMNS': '140', 'LINES': '30', 'NO_COLOR': '', 'TERM': 'xterm-256color'}):
            rendered = panel.theme.render(payload, now=1000)
        plain = panel.theme.ESCAPE.sub('', rendered)
        self.assertIn('CACHE ', plain)
        self.assertNotIn('CACHE█', plain)

    def test_attached_clients_prefers_active_kitty_client_over_idle_background_client(self):
        raw = ('34640|1796006423||RGB,sixel|attached,UTF-8|1000\n'
               '1050958|1796018583|rex 0.1.0-preview.25|RGB|attached,focused,UTF-8|4000')
        with patch.object(panel.graphics, 'tmux',
                          side_effect=lambda *args, socket=None: '$2' if args[0] == 'display-message' else raw):
            clients = panel.graphics.attached_clients('%6', '/tmp/tmux-1000/default')
        self.assertEqual(clients, (('1050958', '1796018583', 'rex 0.1.0-preview.25'),))

    def test_rex_frame_cycling_uses_two_non_colliding_banks_and_static_frames(self):
        self.assertTrue(panel.graphics.client_needs_frame_cycling('rex 0.1.0-preview.25'))
        self.assertFalse(panel.graphics.client_needs_frame_cycling('kitty 0.35.0'))
        self.assertFalse(panel.graphics.client_needs_frame_cycling('ghostty 1.1.0'))
        avatar = panel.KittyAvatar('inst-rex', 'slot-rex')
        first = avatar.draw('haikyu/talk', 1, cycle=True)
        self.assertIn(b'a=t,f=100,i=', first)
        self.assertIn(b'a=p,U=1,i=', first)
        self.assertNotIn(b'a=f,', first)
        self.assertNotIn(b'a=a,', first)
        bank1_ids = list(avatar.active_ids)
        self.assertEqual(len(bank1_ids), panel.theme.REX_MAX_FRAMES)
        # Cycles across pre-uploaded IDs over time without re-uploading.
        t0 = avatar.last_tick
        id0 = avatar.current_id(t0, animate=True)
        id1 = avatar.current_id(t0 + avatar.frame_interval + 0.01, animate=True)
        self.assertEqual(id0, bank1_ids[0])
        self.assertEqual(id1, bank1_ids[1])
        # Switching keys uploads into the opposite bank and defers old bank deletes.
        second = avatar.draw('haikyu/idle', 1, cycle=True)
        bank2_ids = list(avatar.active_ids)
        self.assertTrue(set(bank1_ids).isdisjoint(set(bank2_ids)))
        self.assertNotIn(f'a=d,d=I,i={bank1_ids[0]}'.encode(), second)
        deletes = avatar.flush_deletes(1)
        for old_id in bank1_ids:
            self.assertIn(f'a=d,d=I,i={old_id},q=2'.encode(), deletes)

    def test_osc7501_status_wraps_for_tmux_passthrough(self):
        seq = panel.osc7501_status('codex', 'working', 1)
        self.assertEqual(seq, b'\x1bPtmux;\x1b\x1b]7501;state=working:app=codex\x1b\x1b\\\x1b\\')
        clear = panel.osc7501_status('codex', 'clear', 1)
        self.assertEqual(clear, b'\x1bPtmux;\x1b\x1b]7501;state=clear\x1b\x1b\\\x1b\\')


if __name__ == '__main__':
    unittest.main()
