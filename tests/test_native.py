"""Regression checks for the native footer's screen boundaries and text path."""
import importlib.util
import io
import json
import math
import os
from pathlib import Path
import shlex
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import native_avatar
import native_hud
from sixel_frames import load_frame

spec = importlib.util.spec_from_file_location('native_panel', ROOT/'codex-pane.py')
panel = importlib.util.module_from_spec(spec)
spec.loader.exec_module(panel)


class NativeTest(unittest.TestCase):
    def setUp(self):
        # A real tmux process would wait through the patched time.sleep and
        # advance the fake clock by however long the machine took to answer.
        tmux = patch.object(native_avatar.graphics, 'tmux', return_value='')
        tmux.start()
        self.addCleanup(tmux.stop)

    def run_avatar(self, status, duration=4, payload=lambda path, *a, **kw: str(path).encode()):
        clock = SimpleNamespace(now=100.)
        class Output:
            def __init__(self): self.buffer = io.BytesIO()
        out, draws, reports, reads = Output(), [], [], []
        def sleep(seconds): clock.now += seconds
        def render(*args, **kwargs):
            draws.append(clock.now)
            return payload(*args, **kwargs)
        def provider():
            reads.append(clock.now)
            return 'luffy/idle'
        with patch.dict(os.environ, {'TMUX': 'test', 'TMUX_PANE': '%1'}), \
             patch.object(sys, 'stdout', out), \
             patch.object(native_avatar, 'pane_status', side_effect=lambda *a: status(clock.now)), \
             patch.object(native_avatar, 'client_state', return_value=('sixel', ())), \
             patch.object(native_avatar, '_sixel_static_only', return_value=False), \
             patch.object(native_avatar.time, 'monotonic', side_effect=lambda: clock.now), \
             patch.object(native_avatar.time, 'time', side_effect=lambda: clock.now), \
             patch.object(native_avatar.time, 'sleep', side_effect=sleep), \
             patch.object(os, 'get_terminal_size', return_value=os.terminal_size((12, 5))) as get_size, \
             patch.object(native_avatar, 'folder_for', return_value=Path('/frames')), \
             patch.object(native_avatar.graphics, 'frame_at', side_effect=lambda folder, now: folder/f'{now}.png'), \
             patch.object(native_avatar, 'load_frame', return_value=(1, 1, [(0, 0, 0)], b'\0')), \
             patch.object(native_avatar, 'render_frame', side_effect=render), \
             patch.object(native_avatar, 'write_stats', side_effect=lambda path, data: reports.append(dict(data))):
            native_avatar.paint(provider, seconds=duration)
        return SimpleNamespace(output=out.buffer.getvalue(), draws=draws, reports=reports,
                               reads=reads, size_reads=get_size.call_count)

    def test_hidden_avatar_does_no_frame_or_terminal_work_and_resumes(self):
        result = self.run_avatar(lambda now: (now >= 102, (16, 32), None))
        self.assertTrue(result.reads)
        self.assertGreaterEqual(min(result.reads), 102)
        self.assertEqual(result.size_reads, len(result.reads))
        self.assertEqual(result.reports[0]['pause_reason'], 'hidden')

    def test_continuous_input_pauses_images_then_animation_resumes(self):
        result = self.run_avatar(lambda now: (True, (16, 32), int(min(now, 104))), duration=8)
        self.assertTrue(result.draws)
        self.assertGreaterEqual(min(result.draws), 106)
        self.assertEqual(result.reports[0]['pause_reason'], 'input')
        self.assertFalse(result.reports[-1]['paused'])
        self.assertTrue(all(b-a >= native_avatar.FRAME_INTERVAL-1e-9
                            for a, b in zip(result.draws, result.draws[1:])))

    def test_identical_pixels_in_different_frames_are_not_retransmitted(self):
        result = self.run_avatar(lambda now: (True, (16, 32), None), payload=lambda *a, **kw: b'same-image')
        self.assertGreater(len(result.draws), 1)
        self.assertEqual(result.output.count(b'same-image'), 1)
        self.assertEqual(result.reports[-1]['frames'], 1)

    def test_hidden_window_repaints_same_image_on_return(self):
        result = self.run_avatar(lambda now: (now < 101 or now >= 103, (16, 32), None),
                                 duration=5, payload=lambda *a, **kw: b'same-image')
        self.assertEqual(result.output.count(b'same-image'), 2)

    def test_missing_or_future_input_timestamp_does_not_freeze_animation(self):
        for timestamp in (None, 102, 90):
            self.assertFalse(native_avatar.recent_input(timestamp, 100))

    def test_visibility_tracks_own_window_attachment_and_zoom(self):
        with patch.dict(os.environ, {'TMUX': 'test'}):
            for value, expected in (('1|0|0|1|16|32|100', True), ('0|0|0|1|16|32|100', False),
                                    ('1|0|0|0|16|32|100', False), ('1|1|0|1|16|32|100', False),
                                    ('1|1|1|1|16|32|100', True)):
                with patch.object(native_avatar.graphics, 'tmux', return_value=value):
                    self.assertEqual(native_avatar.pane_status('%1', (10, 20)), (expected, (16, 32), 100))

    def test_all_animation_frames_have_valid_indexed_data(self):
        for path in (ROOT/'assets/cast').glob('*/*/*.png'):
            with self.subTest(frame=path.relative_to(ROOT)):
                w, h, palette, pixels = load_frame(str(path))
                self.assertEqual(len(pixels), w*h)
                self.assertTrue(all(value < len(palette) or value == 255 for value in set(pixels)))

    def test_native_footer_forwards_preferences_without_stale_tmux_overrides(self):
        commands = []
        def tmux(socket, *args, **kwargs):
            commands.append(args)
            return SimpleNamespace(stdout='%20\n' if '-v' in args else '%21\n')
        with tempfile.TemporaryDirectory() as folder, patch.object(native_hud, 'tmux', side_effect=tmux):
            preferences = str(Path(folder)/'preferences with spaces.json')
            native_hud.create('/tmp/test-socket', '%1', ['python3', 'codex-pane.py'], folder,
                              '/tmp/watch-socket', '/tmp', {'AGENT_THEME_PREFERENCES': preferences})
        command = shlex.split(next(args[-1] for args in commands if args[0] == 'split-window' and '-v' in args))
        self.assertIn('AGENT_THEME_PREFERENCES='+preferences, command)
        for key in ('AGENT_THEME_STYLE', 'AGENT_THEME_CAST', 'AGENT_THEME_PREFERENCES'):
            self.assertIn(('-u', key), list(zip(command, command[1:])))

    def test_final_band_stays_inside_pane_after_client_scaling(self):
        # Include the actual source/client mismatch that scrolled Windows.
        for source_height in (16, 19, 20, 32, 34, 48):
            for client_height in (12, 19, 20, 24, 32, 34, 48):
                _, height = native_avatar.canvas(12, 5, 16, source_height)
                scaled = math.floor(height*client_height/source_height)
                final_band = math.ceil(scaled/6)*6
                self.assertLess(final_band, 5*client_height)
        self.assertIsNone(native_avatar.canvas(12, 1, 16, 32))
        self.assertEqual(native_avatar.canvas(12, 5, 16, 32), (192, 126))

    def test_native_text_publishes_state_without_drawing_portrait(self):
        class Output:
            def __init__(self): self.buffer = io.BytesIO()
            def flush(self): pass
        out = Output()
        state = {'busy': False, 'model': 'gpt-6.1-sol', 'effort': 'xhigh',
                 'limits': None, 'context_used': None, 'context_window': None,
                 'speed': None, 'approval': 'on-request', 'ended': 0}
        def render(*args):
            panel.theme.PORTRAIT[:] = ['luffy/idle', ROOT/'assets/cast/luffy/idle/000.png']
            return '\n'.join(['stable native text']*5)
        with tempfile.TemporaryDirectory() as folder:
            target = str(Path(folder)/'portrait.json')
            args = ['codex-pane.py', '--since', '0', '--cwd', '/tmp',
                    '--instance', 'native-test', '--native-state', target]
            with patch.object(sys, 'argv', args), patch.object(sys, 'stdout', out), \
                 patch.object(os, 'get_terminal_size', return_value=os.terminal_size((90, 5))), \
                 patch.object(panel.graphics, 'terminal_kind', return_value='windowsterminal'), \
                 patch.object(panel.graphics, 'position', side_effect=AssertionError('passthrough forbidden')), \
                 patch.object(panel.graphics, 'frame_at', side_effect=AssertionError('image belongs in companion')), \
                 patch.object(panel.theme, 'render', side_effect=render), \
                 patch.object(panel.counters, 'current_state', return_value=state), \
                 patch.object(panel.time, 'sleep', side_effect=KeyboardInterrupt):
                panel.main()
            self.assertEqual(json.loads(Path(target).read_text()), {'key': 'luffy/idle', 'busy': False})
        raw = out.buffer.getvalue()
        self.assertNotIn(b'\x1bP', raw)
        self.assertNotIn(b'2026', raw)
        self.assertFalse(any(0x2800 <= ord(c) <= 0x28ff for c in raw.decode()))
        for row in range(1, 6):
            self.assertIn(f'\x1b[{row};1H'.encode(), raw)

    def test_client_mode_adapts_to_sixel_kitty_and_mixed_clients(self):
        cases = [
            ('$1|on', '10|100||256,RGB,sixel|attached,focused|2000', 'sixel'),
            ('$1|on', '10|100|rex 0.1.0-preview.25|256,RGB|attached,focused|2000', 'kitty'),
            ('$1|all', '10|100|ghostty 1.2.0|256,RGB|attached,focused|2000', 'kitty'),
            ('$1|off', '10|100|rex 0.1.0-preview.25|256,RGB|attached,focused|2000', 'ansi'),
            # Simultaneously active mixed clients fall back safely to ANSI.
            ('$1|on', '10|100||256,RGB,sixel|attached,focused|2000\n11|101|rex 0.1.0-preview.25|256,RGB|attached,focused|2001', 'ansi'),
            # Idle Windows Terminal in the background must not block active Rex Kitty graphics.
            ('$1|on', '10|100||256,RGB,sixel|attached|1000\n11|101|rex 0.1.0-preview.25|256,RGB|attached,focused|2000', 'kitty'),
            # Active Windows Terminal overrides an older Rex client with stale focus flag.
            ('$1|on', '10|100||256,RGB,sixel|attached,focused|3000\n11|101|rex 0.1.0-preview.25|256,RGB|attached,focused|2000', 'sixel'),
            # Within the 5s window, the solely focused client wins immediately.
            ('$1|on', '10|100||256,RGB,sixel|attached|2000\n11|101|rex 0.1.0-preview.25|256,RGB|attached,focused|2002', 'kitty'),
        ]
        with patch.dict(os.environ, {'TMUX': 'test'}):
            for info, clients, expected in cases:
                with self.subTest(info=info, clients=clients):
                    def fake_tmux(*args):
                        return info if args[0] == 'display-message' else clients
                    with patch.object(native_avatar.graphics, 'tmux', side_effect=fake_tmux):
                        self.assertEqual(native_avatar.client_mode('%1'), expected)

    def test_paint_kitty_and_ansi_modes_avoid_sixel_and_clean_up(self):
        real_folder = ROOT/'assets/cast/luffy/idle'
        for mode, clients in (('kitty', (('10', '100', 'rex 0.1.0', '256,RGB'),)),
                              ('ansi', (('10', '100', '', 'sixel'), ('11', '101', 'rex 0.1.0', 'RGB')))):
            with self.subTest(mode=mode):
                clock = SimpleNamespace(now=100.)
                class Output:
                    def __init__(self): self.buffer = io.BytesIO()
                out, reports = Output(), []
                def sleep(seconds): clock.now += seconds
                with patch.dict(os.environ, {'TMUX': 'test', 'TMUX_PANE': '%7'}), \
                     patch.object(sys, 'stdout', out), \
                     patch.object(native_avatar, 'pane_status',
                                  side_effect=lambda *a: (clock.now < 101.5, (16, 32), None)), \
                     patch.object(native_avatar, 'client_state', return_value=(mode, clients)), \
                     patch.object(native_avatar.time, 'monotonic', side_effect=lambda: clock.now), \
                     patch.object(native_avatar.time, 'time', side_effect=lambda: clock.now), \
                     patch.object(native_avatar.time, 'sleep', side_effect=sleep), \
                     patch.object(os, 'get_terminal_size', return_value=os.terminal_size((12, 5))), \
                     patch.object(native_avatar, 'folder_for', return_value=real_folder), \
                     patch.object(native_avatar, 'render_frame',
                                  side_effect=AssertionError('SIXEL must not run in non-SIXEL mode')), \
                     patch.object(native_avatar, 'write_stats',
                                  side_effect=lambda path, data: reports.append(dict(data))):
                    native_avatar.paint(lambda: 'luffy/idle', seconds=2.5)
                raw = out.buffer.getvalue()
                self.assertNotIn(b'\x1bPq', raw)
                self.assertEqual(reports[-1]['mode'], mode)
                if mode == 'kitty':
                    self.assertIn(b'\x1bPtmux;\x1b\x1b_G', raw)
                    self.assertIn('\U0010eeee'.encode(), raw)
                    self.assertIn(b'a=d,d=I,i=', raw)
                else:
                    self.assertNotIn(b'\x1bPtmux;', raw)
                    self.assertIn(b'\x1b[1;2H', raw)

    def test_unattended_session_draws_once_then_pauses_until_activity(self):
        # Activity is 300s old initially (clock starts at 100), then user interacts at clock=103.
        result = self.run_avatar(
            lambda now: (True, (16, 32), -200 if now < 103 else int(now) - 10),
            duration=5,
        )
        self.assertTrue(any(r['pause_reason'] == 'idle' for r in result.reports))
        # Only 1 initial frame drawn while idle, then resumes once activity advances.
        idle_draws = [t for t in result.draws if t < 103]
        active_draws = [t for t in result.draws if t >= 103]
        self.assertEqual(len(idle_draws), 1)
        self.assertTrue(active_draws)

    def test_kitty_mode_clears_pane_background_and_updates_while_idle(self):
        real_folder = ROOT / 'assets/cast/luffy/idle'
        keys = ['luffy/idle', 'luffy/done']
        clock = SimpleNamespace(now=100.)
        class Output:
            def __init__(self): self.buffer = io.BytesIO()
        out, reports, style_calls = Output(), [], []
        def sleep(seconds): clock.now += seconds
        def provider():
            return keys[0] if clock.now < 101.5 else keys[1]
        with patch.dict(os.environ, {'TMUX': 'test', 'TMUX_PANE': '%7'}), \
             patch.object(sys, 'stdout', out), \
             patch.object(native_avatar, 'pane_status', return_value=(True, (16, 32), -200)), \
             patch.object(native_avatar, 'client_state', return_value=('kitty', (('1', '1', 'rex'),))), \
             patch.object(native_avatar, '_sync_pane_style', side_effect=lambda p, m: style_calls.append((p, m))), \
             patch.object(native_avatar.time, 'monotonic', side_effect=lambda: clock.now), \
             patch.object(native_avatar.time, 'time', side_effect=lambda: clock.now), \
             patch.object(native_avatar.time, 'sleep', side_effect=sleep), \
             patch.object(os, 'get_terminal_size', return_value=os.terminal_size((12, 5))), \
             patch.object(native_avatar, 'folder_for', return_value=real_folder), \
             patch.object(native_avatar, 'write_stats', side_effect=lambda path, data: reports.append(dict(data))):
            native_avatar.paint(provider, seconds=2.5)
        self.assertEqual(style_calls, [('%7', 'kitty')])
        self.assertGreaterEqual(reports[-1]['frames'], 2)
        self.assertNotIn(b'48;2;40;44;52', out.buffer.getvalue())
        self.assertNotIn(b'a=f,', out.buffer.getvalue())
        self.assertNotIn(b'a=a,', out.buffer.getvalue())

    def test_rex_kitty_mode_cycles_placeholder_ids_while_active(self):
        real_folder = ROOT / 'assets/cast/haikyu/talk'
        clock = SimpleNamespace(now=100.)
        class Output:
            def __init__(self): self.buffer = io.BytesIO()
        out = Output()
        def sleep(seconds): clock.now += seconds
        with patch.dict(os.environ, {'TMUX': 'test', 'TMUX_PANE': '%9'}), \
             patch.object(sys, 'stdout', out), \
             patch.object(native_avatar, 'pane_status', side_effect=lambda *a: (True, (16, 32), int(clock.now) - 5)), \
             patch.object(native_avatar, 'client_state', return_value=('kitty', (('1', '1', 'rex 0.1.0'),))), \
             patch.object(native_avatar, '_sync_pane_style'), \
             patch.object(native_avatar.time, 'monotonic', side_effect=lambda: clock.now), \
             patch.object(native_avatar.time, 'time', side_effect=lambda: clock.now), \
             patch.object(native_avatar.time, 'sleep', side_effect=sleep), \
             patch.object(os, 'get_terminal_size', return_value=os.terminal_size((12, 5))), \
             patch.object(native_avatar, 'folder_for', return_value=real_folder), \
             patch.object(native_avatar, 'write_stats'):
            native_avatar.paint(lambda: 'haikyu/talk', seconds=1.6)
        raw = out.buffer.getvalue()
        self.assertNotIn(b'a=f,', raw)
        self.assertNotIn(b'a=a,', raw)
        base = native_avatar._kitty_id('%9')
        # Bank 1 IDs (base + 8 + i) should appear in RGB placeholder rows across ticks.
        seen_ids = set()
        for idx in range(8):
            iid = base + 8 + idx
            r, g, b = iid.to_bytes(3, 'big')
            if f'\x1b[38;2;{r};{g};{b}m'.encode() in raw:
                seen_ids.add(iid)
        self.assertGreaterEqual(len(seen_ids), 2)

    def test_sixel_static_only_on_tmux_3_6(self):
        with patch.dict(os.environ, {'TMUX': 'test'}):
            for ver, expected in (('3.6', True), ('3.6a', True), ('3.6b', False), ('3.7', False), ('3.5a', False)):
                with patch.object(native_avatar.graphics, 'tmux', return_value=ver):
                    self.assertEqual(native_avatar._sixel_static_only(), expected, ver)


if __name__ == '__main__':
    unittest.main()
