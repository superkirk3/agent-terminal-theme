"""Guards for the costs paid on every refresh."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import portable_images
import statusline


class RefreshCostTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        environment = patch.dict(os.environ, {'TMPDIR': self.temp.name, 'REX_BLOCK': 'block:test'})
        environment.start()
        self.addCleanup(environment.stop)

    def rex(self, state):
        return subprocess.CompletedProcess([], 0, stdout=json.dumps({'records': [{'state': state}]}))

    def test_entry_point_stays_small_and_exposes_the_renderer(self):
        self.assertLess(len((ROOT/'statusline.py').read_bytes()), 2000)
        self.assertEqual(statusline.__name__, 'statusline_core')

    def test_import_leaves_expensive_modules_unloaded(self):
        code = ('import sys; import statusline; '
                'print([m for m in ("subprocess", "tempfile") if m in sys.modules])')
        out = subprocess.run([sys.executable, '-c', code], cwd=ROOT, capture_output=True, text=True, check=True)
        self.assertEqual(out.stdout.strip(), '[]')

    def test_rex_status_is_reused_while_nothing_can_block(self):
        with patch.object(statusline.subprocess, 'run', return_value=self.rex('working')) as run:
            statusline.rex_status()
            cache = next(Path(statusline._cache_dir()).glob('rex-*.json'))
            old = time.time()-8
            os.utime(cache, (old, old))
            self.assertEqual(statusline.rex_status(statusline.REX_TTL)['state'], 'working')
            self.assertEqual(run.call_count, 1)
            statusline.rex_status(statusline.REX_TTL_LIVE)
            self.assertEqual(run.call_count, 2)

    def test_blocked_rex_status_expires_quickly(self):
        with patch.object(statusline.subprocess, 'run', return_value=self.rex('blocked')) as run:
            statusline.rex_status()
            cache = next(Path(statusline._cache_dir()).glob('rex-*.json'))
            old = time.time()-8
            os.utime(cache, (old, old))
            run.return_value = self.rex('working')
            self.assertEqual(statusline.rex_status(statusline.REX_TTL)['state'], 'working')

    def test_known_character_does_not_rewrite_the_registry(self):
        cast, now = {'luffy': {}, 'goku': {}}, 1000.0
        name = statusline.choose_character(cast, 'session', '/tmp', now, pinned='')
        registry = next(Path(self.temp.name).glob('claude-cast-*.json'))
        before = registry.stat().st_mtime_ns
        self.assertEqual(statusline.choose_character(cast, 'session', '/tmp', now+30, pinned=''), name)
        self.assertEqual(registry.stat().st_mtime_ns, before)
        self.assertEqual(statusline.choose_character(cast, 'session', '/tmp', now+90, pinned=''), name)
        self.assertNotEqual(registry.stat().st_mtime_ns, before)

    def test_transcript_tokens_are_counted_incrementally(self):
        def row(identity, tokens, **extra):
            return json.dumps({'type': 'assistant', 'message': {
                'id': identity, 'usage': {'output_tokens': tokens}}, **extra})+'\n'
        path = Path(self.temp.name)/'session.jsonl'
        def count(): return statusline._transcript_output_tokens(str(path), path.stat())
        path.write_text(row('a', 5)+row('a', 9)+row('side', 50, isSidechain=True))
        self.assertEqual(count(), 9)
        partial = row('b', 4)
        with path.open('a') as stream: stream.write(row('a', 12)+partial[:20])
        self.assertEqual(count(), 12)
        with path.open('a') as stream: stream.write(partial[20:])
        self.assertEqual(count(), 16)
        path.write_text(row('c', 3))
        self.assertEqual(count(), 3)

    def test_pane_clients_needs_one_tmux_call(self):
        reply = '1|0|1|1\n10|100|rex 0.1.0|256,RGB|attached,focused|2000'
        with patch.object(portable_images, 'tmux', return_value=reply) as tmux:
            self.assertEqual(portable_images.pane_clients('%1'), (True, (('10', '100', 'rex 0.1.0'),)))
            self.assertEqual(tmux.call_count, 1)
        with patch.object(portable_images, 'tmux', return_value='0|0|1|1\n10|100|rex|x|y|1'):
            self.assertEqual(portable_images.pane_clients('%1'), (False, ()))


if __name__ == '__main__':
    unittest.main()
