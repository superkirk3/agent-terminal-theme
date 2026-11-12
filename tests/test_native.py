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
            self.assertEqual(json.loads(Path(target).read_text()), {'key': 'luffy/idle'})
        raw = out.buffer.getvalue()
        self.assertNotIn(b'\x1bP', raw)
        self.assertNotIn(b'2026', raw)
        self.assertFalse(any(0x2800 <= ord(c) <= 0x28ff for c in raw.decode()))
        for row in range(1, 6):
            self.assertIn(f'\x1b[{row};1H'.encode(), raw)


if __name__ == '__main__':
    unittest.main()
