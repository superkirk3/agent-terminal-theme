"""Selections must survive restarts and reach both renderers without relaunching."""
import contextlib
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import statusline
import theme
import theme_config as config


class ThemeTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name)/'local preferences/preferences.json'
        self.environment = patch.dict(os.environ, {'AGENT_THEME_PREFERENCES': str(self.path),
                                      'AGENT_THEME_CAST': '', 'AGENT_THEME_STYLE': '',
                                      'CLAUDE_STATUSLINE_CAST': '', 'CLAUDE_STATUSLINE_STYLE': '',
                                      'COPILOT_STATUSLINE_CAST': '', 'COPILOT_STATUSLINE_STYLE': '',
                                      'AGY_STATUSLINE_CAST': '', 'AGY_STATUSLINE_STYLE': '',
                                      'NO_COLOR': '', 'COLUMNS': '180', 'LINES': '30', 'TERM': 'xterm-256color'})
        self.environment.start()

    def tearDown(self):
        self.environment.stop()
        self.temp.cleanup()

    def test_both_agents_switch_and_partial_updates_preserve_other_choices(self):
        config.save_selection(cast='luffy', style='mecha')
        config.save_selection('claude', cast='gojo')
        self.assertEqual(config.effective_preferences('codex'), {'cast': 'luffy', 'style': 'mecha'})
        self.assertEqual(config.effective_preferences('claude'), {'cast': 'gojo', 'style': 'mecha'})
        config.save_selection(style='pill')
        self.assertEqual(config.effective_preferences('claude'), {'cast': 'gojo', 'style': 'pill'})
        self.assertEqual(config.effective_preferences('codex'), {'cast': 'luffy', 'style': 'pill'})
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.path.parent.stat().st_mode & 0o777, 0o700)

    def test_environment_overrides_only_its_own_agent_and_reset_keeps_other_agent(self):
        config.save_selection(cast='luffy', style='mecha')
        os.environ.update({'AGENT_THEME_CAST': 'goku', 'CLAUDE_STATUSLINE_STYLE': 'card'})
        self.assertEqual(config.effective_preferences('codex'), {'cast': 'goku', 'style': 'mecha'})
        self.assertEqual(config.effective_preferences('claude'), {'cast': 'luffy', 'style': 'card'})
        config.save_selection('codex', reset=True)
        self.assertEqual(config.effective_preferences('codex'), {'cast': 'goku', 'style': 'random'})
        self.assertEqual(config.effective_preferences('claude')['cast'], 'luffy')
        config.save_selection(reset=True)
        self.assertEqual(config.effective_preferences('claude')['cast'], 'random')

    def test_running_renderer_rereads_character_and_layout_for_each_agent(self):
        data = {'session_id': 'switch-test', 'cwd': '~/projects/example',
                'model': {'display_name': 'Example Model'}, '_image_protocol': '',
                '_cast_state': 'idle', '_activity_state': 'IDLE', '_text_panel_only': True}
        for agent in config.AGENTS:
            with self.subTest(agent=agent):
                data['_agent'] = agent
                config.save_selection(agent, cast='luffy', style='mecha')
                first = statusline.render(data, now=1000)
                self.assertIn('LUFFY', first)
                self.assertTrue(statusline.PORTRAIT[0].startswith('luffy/'))
                config.save_selection(agent, style='pill')
                restyled = statusline.render(data, now=1000)
                self.assertIn('LUFFY', restyled)
                self.assertNotEqual(first, restyled)
                config.save_selection(agent, cast='goku')
                second = statusline.render(data, now=1000)
                self.assertIn('GOKU', second)
                self.assertNotIn('LUFFY', second)
                self.assertTrue(statusline.PORTRAIT[0].startswith('goku/'))

    def test_bad_input_never_writes_and_broken_file_does_not_break_renderer(self):
        for arguments in ({'cast': '../../invalid'}, {'style': 'unknown'}, {}):
            with self.assertRaises(ValueError): config.save_selection(**arguments)
        self.assertFalse(self.path.exists())
        self.path.parent.mkdir()
        self.path.write_text('{broken')
        self.assertEqual(config.effective_preferences('codex'), {'cast': 'random', 'style': 'random'})
        with self.assertRaises(ValueError): config.save_selection(cast='luffy')
        self.assertEqual(self.path.read_text(), '{broken')

    def test_interactive_menu_saves_both_agents_without_shell_exports(self):
        output = io.StringIO()
        # target=both; character=random; layout=card
        with patch.object(sys.stdin, 'isatty', return_value=True), \
             patch.object(sys, 'argv', ['agent-theme']), \
             patch('builtins.input', side_effect=['1', '1', str(config.STYLES.index('card')+2)]), \
             contextlib.redirect_stdout(output):
            theme.main()
        for agent in config.AGENTS:
            self.assertEqual(config.effective_preferences(agent), {'cast': 'random', 'style': 'card'})

    def test_noninteractive_cli_persists_choices_and_no_argument_does_not_wait(self):
        command = [sys.executable, str(ROOT/'theme.py')]
        result = subprocess.run(command+['set', '--cast', 'luffy', '--style', 'minimal'],
                                capture_output=True, text=True, check=True)
        self.assertIn('codex: cast=luffy  style=minimal', result.stdout)
        result = subprocess.run(command+['show'], capture_output=True, text=True, check=True)
        self.assertIn('claude: cast=luffy  style=minimal', result.stdout)
        before = self.path.read_bytes()
        result = subprocess.run(command, input='', capture_output=True, text=True, check=True, timeout=5)
        self.assertIn('usage:', result.stdout)
        self.assertEqual(self.path.read_bytes(), before)

    def test_cancelling_menu_does_not_save_a_partial_selection(self):
        with patch.object(sys.stdin, 'isatty', return_value=True), \
             patch.object(sys, 'argv', ['agent-theme']), \
             patch('builtins.input', side_effect=['1', '1', KeyboardInterrupt]), \
             contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as error: theme.main()
        self.assertEqual(error.exception.code, 130)
        self.assertFalse(self.path.exists())

    def test_fzf_live_actions_preview_target_isolation_and_cancel_rollback(self):
        config.save_selection(cast='luffy', style='mecha')
        original = self.path.read_text(encoding='utf-8')
        state_file = Path(self.temp.name)/'fzf-state.json'
        targets, idx = theme._target_choices()
        rows, keys = theme._format_cast_rows()
        self.assertIn('nba', keys)
        self.assertTrue(any('\t' in r and 'NBA 传奇' in r for r in rows))
        state_file.write_text(theme.json.dumps({
            'targets': targets, 'target_idx': idx, 'cast': 'luffy', 'style': 'mecha',
            'styles': [*config.STYLES, 'random'], 'style_idx': 0, 'keys': keys,
            'had_prefs': True, 'original_text': original,
        }), encoding='utf-8')

        # Focus move updates live preferences immediately.
        theme.fzf_action(str(state_file), 'focus', 'nba')
        self.assertEqual(config.effective_preferences('codex')['cast'], 'nba')
        # Right arrow cycles layout live.
        theme.fzf_action(str(state_file), 'style-next')
        self.assertEqual(config.effective_preferences('codex')['style'], config.STYLES[1])
        # Switching target restores All clients and applies only to the newly selected scope.
        theme.fzf_action(str(state_file), 'target-next')
        # Preview renders scope header, style strip, and 5-line statusline.
        preview_out = io.StringIO()
        with contextlib.redirect_stdout(preview_out):
            theme.fzf_preview(str(state_file), 'nba')
        preview_text = preview_out.getvalue()
        self.assertIn('SCOPE', preview_text)
        self.assertIn(config.STYLES[1].upper(), preview_text)
        self.assertGreaterEqual(len(preview_text.splitlines()), 7)

        # Random emits a valid fzf transform action.
        rand_out = io.StringIO()
        with contextlib.redirect_stdout(rand_out):
            theme.fzf_action(str(state_file), 'random')
        self.assertRegex(rand_out.getvalue().strip(), r'^pos\(\d+\)\+refresh-preview$')

        # Esc rollback in fzf_interactive restores exact preferences from before opening.
        before_cancel = self.path.read_text(encoding='utf-8')
        def fake_fzf_cancel(cmd, **kwargs):
            # Simulate live focus change during fzf session followed by Esc (code 130).
            config.save_selection(cast='haikyu', style='zen')
            return subprocess.CompletedProcess(cmd, 130)

        with patch.object(theme.subprocess, 'run', side_effect=fake_fzf_cancel), \
             contextlib.redirect_stdout(io.StringIO()):
            theme.fzf_interactive()
        self.assertEqual(self.path.read_text(encoding='utf-8'), before_cancel)

    def test_fzf_preview_renders_kitty_real_image_and_realistic_reset_times(self):
        state_file = Path(self.temp.name)/'kitty-preview.json'
        targets, idx = theme._target_choices()
        _, keys = theme._format_cast_rows()
        state_file.write_text(theme.json.dumps({
            'targets': targets, 'target_idx': idx, 'cast': 'nba', 'style': 'scoreboard',
            'styles': [*config.STYLES, 'random'], 'style_idx': 4, 'keys': keys,
            'preview_mode': 'kitty', 'preview_tty': '/dev/pts/99', 'preview_wrap': 1,
        }), encoding='utf-8')
        uploads = []
        preview_out = io.StringIO()
        with patch.object(statusline, '_write_tty_bounded',
                          side_effect=lambda tty, payload, timeout=0.25: uploads.append((tty, payload)) or True), \
             contextlib.redirect_stdout(preview_out):
            theme.fzf_preview(str(state_file), 'nba')
        text = preview_out.getvalue()
        self.assertEqual(len(uploads), 1)
        self.assertEqual(uploads[0][0], '/dev/pts/99')
        self.assertIn(b'\x1bPtmux;\x1b\x1b_G', uploads[0][1])
        self.assertIn('\U0010eeee', text)
        self.assertNotIn('23148D', text)

    def test_shuffle_all_and_post_pick_scope_selection(self):
        fake_sessions = [
            {'agent': 'codex', 'session_id': 'sess-a', 'aliases': [], 'cwd': '/tmp/proj-a',
             'choices': {'cast': 'luffy', 'style': 'mecha'}},
            {'agent': 'codex', 'session_id': 'sess-b', 'aliases': [], 'cwd': '/tmp/proj-b',
             'choices': {'cast': 'luffy', 'style': 'mecha'}},
            {'agent': 'claude', 'session_id': 'sess-c', 'aliases': [], 'cwd': '/tmp/proj-c',
             'choices': {'cast': 'luffy', 'style': 'mecha'}},
        ]
        with patch.object(theme.sessions, 'records', return_value=fake_sessions), \
             contextlib.redirect_stdout(io.StringIO()):
            summary = theme.shuffle_all(seed=42)
        self.assertEqual(len(summary), len(config.AGENTS) + len(fake_sessions))
        sess_casts = [config.effective_preferences(s['agent'], session_id=s['session_id'])['cast'] for s in fake_sessions]
        # Distinct characters across the 3 shuffled running sessions.
        self.assertEqual(len(set(sess_casts)), 3)

        # Post-pick: selecting a single session (row 3 = codex:sess-a) modifies only that session.
        calls = iter([
            subprocess.CompletedProcess([], 0, stdout='\nnba\tNBA\n'),
            subprocess.CompletedProcess([], 0, stdout='3\tsess-a\n'),
        ])
        with patch.object(theme.sessions, 'records', return_value=fake_sessions), \
             patch.object(theme, '_detect_preview_graphics', return_value=('ansi', '', 0)), \
             patch.object(theme.subprocess, 'run', side_effect=lambda *a, **kw: next(calls)), \
             contextlib.redirect_stdout(io.StringIO()):
            theme.fzf_interactive()
        self.assertEqual(config.effective_preferences('codex', session_id='sess-a')['cast'], 'nba')
        self.assertNotEqual(config.effective_preferences('codex', session_id='sess-b')['cast'], 'nba')

        # Post-pick: selecting Apply All (row 0) clears session overrides so every session updates.
        calls_all = iter([
            subprocess.CompletedProcess([], 0, stdout='\nhaikyu\tHAIKYU\n'),
            subprocess.CompletedProcess([], 0, stdout='0\tall\n'),
        ])
        with patch.object(theme.sessions, 'records', return_value=fake_sessions), \
             patch.object(theme, '_detect_preview_graphics', return_value=('ansi', '', 0)), \
             patch.object(theme.subprocess, 'run', side_effect=lambda *a, **kw: next(calls_all)), \
             contextlib.redirect_stdout(io.StringIO()):
            theme.fzf_interactive()
        for s in fake_sessions:
            self.assertEqual(config.effective_preferences(s['agent'], session_id=s['session_id'])['cast'], 'haikyu')

        # Ctrl-A inside theme picker triggers shuffle_all directly without opening step 2.
        with patch.object(theme.sessions, 'records', return_value=fake_sessions), \
             patch.object(theme, '_detect_preview_graphics', return_value=('ansi', '', 0)), \
             patch.object(theme.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, stdout='ctrl-a\nnba\tNBA\n')), \
             contextlib.redirect_stdout(io.StringIO()):
            theme.fzf_interactive()
        after_ctrl_a = {config.effective_preferences(s['agent'], session_id=s['session_id'])['cast'] for s in fake_sessions}
        self.assertEqual(len(after_ctrl_a), 3)

    def test_next_and_prev_quick_cycle_cast_and_style(self):
        config.save_selection(cast='nba', style='scoreboard')
        with contextlib.redirect_stdout(io.StringIO()):
            theme.step_selection(1, what='style')
        self.assertEqual(config.effective_preferences('codex'), {'cast': 'nba', 'style': 'cyber'})
        with contextlib.redirect_stdout(io.StringIO()):
            theme.step_selection(-1, what='style')
        self.assertEqual(config.effective_preferences('codex'), {'cast': 'nba', 'style': 'scoreboard'})
        with contextlib.redirect_stdout(io.StringIO()):
            theme.step_selection(1, what='cast')
        self.assertNotEqual(config.effective_preferences('codex')['cast'], 'nba')


if __name__ == '__main__': unittest.main()
