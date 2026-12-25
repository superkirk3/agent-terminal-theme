"""The shared animator that moves status line avatars in static-image terminals."""
import json
import os
from pathlib import Path
import pty
import re
import select
import subprocess
import sys
import tempfile
import time
import tty
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import avatar_animator as animator
import statusline


class AnimatorTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.frames = [str(p) for p in (statusline.animation('gojo/talk')[0][i] for i in (0, 1, 3))]
        self.sent = []

    def write(self, tty, payload, timeout):
        self.sent.append((tty, payload))
        return True

    def state(self, name='one', now=1000.0, **changes):
        value = {'tty': '/dev/pts/x', 'layers': 0, 'image_id': 77, 'cells': [10, 5],
                 'frames': self.frames, 'interval': .3, 'owner': 0, 'busy': True, **changes}
        path = self.directory / f'avatar-{name}.json'
        path.write_text(json.dumps(value))
        os.utime(path, (now, now))

    def test_frames_replace_the_same_image_at_the_requested_pace(self):
        self.state()
        shared = animator.Animator(self.directory, self.write)
        shared.scan(1000.0)
        self.assertAlmostEqual(shared.step(1000.0), 1000.3)
        shared.step(1000.1)
        self.assertEqual(len(self.sent), 1)
        shared.step(1000.31)
        shared.step(1000.62)
        self.assertEqual(len({payload for _, payload in self.sent}), 3)
        self.assertTrue(all(b'i=77,' in payload for _, payload in self.sent))

    def test_one_process_serves_every_terminal(self):
        self.state('one', tty='/dev/pts/a')
        self.state('two', tty='/dev/pts/b', image_id=78)
        shared = animator.Animator(self.directory, self.write)
        shared.scan(1000.0)
        shared.step(1000.0)
        self.assertEqual({tty for tty, _ in self.sent}, {'/dev/pts/a', '/dev/pts/b'})

    def test_motion_stops_when_idle_abandoned_or_orphaned(self):
        shared = animator.Animator(self.directory, self.write)
        self.state()
        shared.scan(1000.0)
        self.state(now=1100.0, busy=False)
        shared.scan(1100.0)
        self.assertIsNotNone(shared.step(1100.0))
        self.state(now=1121.0, busy=False)
        shared.scan(1121.0)
        self.assertIsNone(shared.step(1121.0))
        self.state(now=1200.0)
        shared.scan(1231.0)
        self.assertIsNone(shared.step(1231.0))
        gone = subprocess.Popen(['true'])
        gone.wait()
        self.state(now=1300.0, owner=gone.pid)
        shared.scan(1300.0)
        self.assertIsNone(shared.step(1300.0))

    def test_a_failed_terminal_is_left_alone_until_the_next_refresh(self):
        self.state()
        shared = animator.Animator(self.directory, lambda *_: False)
        shared.scan(1000.0)
        self.assertIsNone(shared.step(1000.0))
        self.assertIsNone(shared.step(1001.0))

    def test_stalled_terminal_never_blocks_the_other_sessions(self):
        leader, follower = pty.openpty()
        self.addCleanup(os.close, leader)
        self.addCleanup(os.close, follower)
        start = time.monotonic()
        self.assertFalse(animator.write_tty(os.ttyname(follower), b'x' * 4_000_000))
        self.assertLess(time.monotonic() - start, 2)

    def test_a_busy_terminal_never_shows_image_data_as_text(self):
        leader, follower = pty.openpty()
        tty.setraw(follower)
        name = os.ttyname(follower)
        script = ('import os,sys,time\n'
                  'sys.path.insert(0, sys.argv[1])\n'
                  'import avatar_animator as a\n'
                  'end = time.time() + 2\n'
                  'if sys.argv[3] == "image":\n'
                  '    frame = a.frame_payload(9, os.urandom(9000), 0, 10, 5)\n'
                  '    while time.time() < end: a.write_tty(sys.argv[2], frame); time.sleep(.005)\n'
                  'else:\n'
                  '    fd = os.open(sys.argv[2], os.O_WRONLY | os.O_NOCTTY)\n'
                  '    text = b"\\x1b[1;1H" + (b"~" * 180 + b"\\r\\n") * 60\n'
                  '    while time.time() < end: os.write(fd, text); time.sleep(.003)\n')
        writers = [subprocess.Popen([sys.executable, '-c', script, str(ROOT), name, role])
                   for role in ('image', 'text')]
        output = bytearray()
        while select.select([leader], [], [], .3)[0] or any(w.poll() is None for w in writers):
            if select.select([leader], [], [], 0)[0]:
                output += os.read(leader, 4096)
                time.sleep(.0004)  # slower than the writers, so the buffer fills up
        os.close(leader)
        os.close(follower)
        self.assertGreater(output.count(b'a=p,U=1'), 5)
        text = re.sub(rb'\x1b_G[^\x1b]*\x1b\\', b'', bytes(output))
        self.assertEqual(text.count(b'\x1b_G'), 0)
        self.assertEqual(len(re.findall(rb'[A-Za-z0-9+/]{40}', text)), 0)

    def test_status_line_starts_the_animator_only_for_active_work(self):
        target = ('_dev_pts_9-s', '/dev/pts/9', False)
        with patch.object(statusline, 'kitty_target', return_value=target), \
             patch.object(statusline, '_cache_dir', return_value=self.directory), \
             patch.object(animator, 'spawn') as spawn:
            statusline.animate_later('gojo/idle', 5, 's', False)
            spawn.assert_not_called()
            statusline.animate_later('gojo/talk', 5, 's', True)
            spawn.assert_called_once()
            with patch.dict(os.environ, {'CLAUDE_STATUSLINE_ANIMATE': 'off'}):
                statusline.animate_later('gojo/talk', 5, 's', True)
            spawn.assert_called_once()
        state = json.loads((self.directory / 'avatar-_dev_pts_9-s.json').read_text())
        self.assertEqual((state['tty'], state['image_id'], state['busy']), ('/dev/pts/9', 5, True))


if __name__ == '__main__':
    unittest.main()
