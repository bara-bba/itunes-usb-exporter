"""python -m unittest discover tests"""
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import export_playlists as ex  # noqa: E402


class InterruptedCopy(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.drive = os.path.join(self.tmp, 'drive')
        data, playlists = os.path.join(self.tmp, 'nas', 'data'), os.path.join(self.tmp, 'nas', 'playlists')
        for d in (self.drive, os.path.join(data, 'A', 'B'), playlists):
            os.makedirs(d)
        with open(os.path.join(data, 'A', 'B', 'song.m4a'), 'wb') as f:
            f.write(b'x' * 1000)
        with open(os.path.join(playlists, 'Set.m3u8'), 'w', encoding='utf-8') as f:
            f.write('#EXTM3U\n../data/A/B/song.m4a\n')
        self.playlists = ex.load_m3u_playlists(playlists, data)

    def check(self, layout, path):
        def cut(src, dst, **kw):
            with open(dst, 'wb') as f:
                f.write(b'x' * 400)
            raise OSError('drive pulled')

        with mock.patch.object(ex.shutil, 'copyfile', cut), self.assertRaises(OSError):
            ex.export(self.drive, self.playlists, layout=layout, log=lambda m: None)
        ex.export(self.drive, self.playlists, layout=layout, log=lambda m: None)
        self.assertEqual(os.path.getsize(os.path.join(self.drive, path)), 1000)
        self.assertEqual(ex.compare_rels(self.playlists[0], ex.drive_state(self.drive).get('Set'))[0], 'in sync')
        files = [f for _, _, fs in os.walk(self.drive) for f in fs]
        self.assertEqual(files.count('song.m4a'), 1)
        self.assertFalse([f for f in files if f.endswith('.part')])

    def test_mixxx(self):
        self.check('mixxx', 'Music/A/B/song.m4a')

    def test_traktor(self):
        self.check('traktor', 'Set/song.m4a')


if __name__ == '__main__':
    unittest.main()
