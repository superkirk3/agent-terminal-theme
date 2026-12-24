"""Every layout must stay five rows tall and inside the terminal."""
import itertools
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import signature_layouts
import statusline
import theme_config

FULL = {'rate_limits': {'five_hour': {'used_percentage': 63, 'resets_at': 8200},
                        'seven_day': {'used_percentage': 91, 'resets_at': 200000}},
        'context_window': {'context_window_size': 1000000, 'used_percentage': 42},
        'cost': {'total_cost_usd': 12.4, 'total_duration_ms': 5400000}, 'fast_mode': True,
        '_tokens_per_second': 60.4, 'permission_mode': 'bypassPermissions'}
PAYLOADS = (FULL, {}, {'context_window': {'used_percentage': 0}, 'prompt_cache': {'hit_ratio': .9}},
            {**FULL, 'context_window': {'used_percentage': 100}})


class LayoutTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        environment = patch.dict(os.environ, {
            'AGENT_THEME_PREFERENCES': str(Path(self.temp.name)/'preferences.json'), 'TMPDIR': self.temp.name,
            'TERM': 'xterm-256color', 'NO_COLOR': '', 'LINES': '30', 'CLAUDE_STATUSLINE_ROTATION': 'activity'})
        environment.start()
        self.addCleanup(environment.stop)

    def render(self, cast, style, columns, payload, **environment):
        data = {'session_id': 'layout', 'cwd': '/srv/'+'long-directory/'*6+'project',
                'model': {'display_name': 'Example Model'}, 'effort_level': 'high', '_text_panel_only': True,
                '_image_protocol': '', '_theme_register': False, '_activity_state': 'USING TOOL',
                '_cast_state': 'tool', **payload}
        with patch.dict(os.environ, {'CLAUDE_STATUSLINE_CAST': cast, 'CLAUDE_STATUSLINE_STYLE': style,
                                     'COLUMNS': str(columns), **environment}), \
             patch.object(statusline, 'git_info', return_value=('feature/a-rather-long-branch-name', True)):
            return statusline.render(data, now=1000).splitlines()

    def test_all_styles_fit_every_width_and_payload(self):
        for style, columns, payload in itertools.product(theme_config.STYLES, (60, 72, 90, 120, 200), PAYLOADS):
            rows = self.render('gojo', style, columns, payload)
            self.assertEqual(len(rows), 5, (style, columns))
            for row in rows:
                self.assertLessEqual(statusline.width(row), columns, (style, columns))

    def test_flagship_styles_work_for_every_character(self):
        for cast, style in itertools.product(theme_config.catalog(), theme_config.FLAGSHIP_STYLES):
            rows = self.render(cast, style, 120, FULL)
            self.assertEqual(len(rows), 5, (cast, style))
            self.assertLessEqual(max(map(statusline.width, rows)), 120, (cast, style))
            plain = statusline.ESCAPE.sub('', '\n'.join(rows))
            for value in ('42%', '63%', '91%', 'project', 'Example Model', 'USING TOOL', 'BYPASS'):
                self.assertIn(value, plain, (cast, style))

    def test_no_color_emits_no_escape_sequences(self):
        for style in theme_config.FLAGSHIP_STYLES:
            self.assertNotIn('\x1b', '\n'.join(self.render('luffy', style, 120, FULL, NO_COLOR='1')))

    def test_every_character_has_a_second_colour_and_lettering(self):
        for name, spec in theme_config.catalog().items():
            self.assertEqual(len(spec['accent2']), 3, name)
            for title in (name, *spec.get('members', {})):
                self.assertTrue(set(title.upper()) <= set(signature_layouts.FONT), title)

    def test_gradient_ends_match_the_character_colours(self):
        for color in ((255, 140, 30), (80, 150, 255), (0, 0, 0), (255, 255, 255)):
            for got, wanted in zip(signature_layouts.blend(color, (10, 20, 30), 0), color):
                self.assertAlmostEqual(got, wanted, delta=2)


if __name__ == '__main__':
    unittest.main()
