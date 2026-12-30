"""The PC version against folders standing in for the NAS and the USB drive."""
import os
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'server'))
import app  # noqa: E402
import pc  # noqa: E402


def write(path, content):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'wb') as f:
        f.write(content)


class PC(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.nas, self.usb = os.path.join(self.tmp, 'nas'), os.path.join(self.tmp, 'usb')
        os.makedirs(self.usb)
        for n in '123':
            write(f'{self.nas}/data/Artist/Album/{n}.m4a', n.encode() * 1000)
        write(f'{self.nas}/playlists/One.m3u8', b'#EXTM3U\n../data/Artist/Album/1.m4a\n../data/Artist/Album/2.m4a\n')
        write(f'{self.nas}/playlists/Two.m3u8', b'#EXTM3U\r\nZ:\\data\\Artist\\Album\\3.m4a\r\n../data/gone.m4a\r\n')
        drive = {'root': self.usb, 'label': 'TEST', 'fstype': 'FAT32'}
        for p in (mock.patch.multiple(pc, NAS=self.nas, LOCAL=os.path.join(self.tmp, 'pc'), chosen=None),
                  mock.patch.object(pc, 'removable_drives', lambda: [drive])):
            p.start()
            self.addCleanup(p.stop)
        pc.setup()
        pc.sync.update(names=None, name='')
        pc.want(['One', 'Two'], True)

    def rows(self):
        return {p['name']: p for p in app.state()['playlists']}

    def export(self, names, **kw):
        app.job.update(running=True, error='', summary='', log=[])
        app.run_export(set(names), kw.get('remove', False), kw.get('prune', False), 'mixxx')

    def test_download_then_export_without_the_nas(self):
        pc.sync_once()
        rows = self.rows()
        self.assertEqual((rows['One']['songs'], rows['One']['missing_count']), (2, 0))
        self.assertEqual((rows['Two']['songs'], rows['Two']['missing_count']), (1, 1))
        os.rename(self.nas, self.nas + '-off')
        self.export(['One', 'Two'])
        self.assertEqual(app.job['error'], '')
        with open(f'{self.usb}/Music/Artist/Album/3.m4a', 'rb') as f:
            self.assertEqual(f.read(), b'3' * 1000)
        self.assertEqual({p['state'] for p in self.rows().values()}, {'in sync'})

    def test_nas_goes_away_and_comes_back(self):
        real, copied = shutil.copyfile, []

        def flaky(src, dst):
            if src.endswith('2.m4a') and not copied.count('cut'):
                write(dst, b'2' * 300)
                copied.append('cut')
                os.rename(self.nas, self.nas + '-off')
                raise OSError(22, 'network name gone', None, 64)
            copied.append(os.path.basename(src))
            return real(src, dst)

        with mock.patch.object(pc.ex.shutil, 'copyfile', flaky):
            with self.assertRaises(OSError):
                pc.sync_once()
            self.assertEqual(self.rows(), {})          # half a playlist is not offered
            self.assertEqual(pc.wanted, ['One', 'Two'])
            os.rename(self.nas + '-off', self.nas)
            pc.sync_once()
        self.assertEqual(set(self.rows()), {'One', 'Two'})
        self.assertEqual(copied.count('1.m4a'), 1)     # not downloaded twice
        self.assertEqual(os.path.getsize(f'{pc.LOCAL}/data/Artist/Album/2.m4a'), 1000)
        self.assertEqual(pc.wanted, [])

    def test_playlists_follow_the_nas_but_not_an_empty_answer(self):
        pc.sync_once()
        os.remove(f'{self.nas}/playlists/Two.m3u8')
        pc.sync_once()
        self.assertEqual(set(self.rows()), {'One'})
        os.remove(f'{self.nas}/playlists/One.m3u8')
        with self.assertRaises(OSError):
            pc.sync_once()
        self.assertEqual(set(self.rows()), {'One'})

    def test_second_start_downloads_only_what_changed(self):
        pc.sync_once()
        write(f'{self.nas}/data/Artist/Album/4.m4a', b'4' * 1000)
        write(f'{self.nas}/playlists/One.m3u8', b'#EXTM3U\n../data/Artist/Album/1.m4a\n../data/Artist/Album/4.m4a\n')
        os.utime(f'{self.nas}/playlists/One.m3u8', (1e9, 1e9))   # same size as before, other date
        with mock.patch.object(pc.ex.shutil, 'copyfile', side_effect=shutil.copyfile) as copy:
            pc.sync_once()
        self.assertEqual([os.path.basename(c.args[0]) for c in copy.call_args_list], ['One.m3u8', '4.m4a'])
        self.assertEqual(self.rows()['One']['songs'], 2)

    def test_stops_before_the_disk_is_full(self):
        with mock.patch.object(pc, 'KEEP_FREE', 2 ** 60), self.assertRaisesRegex(RuntimeError, 'free on this PC'):
            pc.sync_once()
        self.assertEqual(self.rows(), {})

    def test_only_ticked_playlists_are_downloaded(self):
        pc.want(['Two'], False)
        pc.sync_once()
        self.assertEqual(set(self.rows()), {'One'})
        self.assertFalse(os.path.exists(f'{pc.LOCAL}/data/Artist/Album/3.m4a'))
        self.assertEqual(pc.state()['pc']['not_here'], [{'name': 'Two', 'wanted': False, 'on_drive': False}])

    def copied_from(self, **drive_songs):
        """Puts playlist One on the drive with these songs; returns {song: 'usb'|'nas'} after downloading it."""
        for n, content in drive_songs.items():
            write(f'{self.usb}/Music/Artist/Album/{n[1:]}.m4a', content)
        write(f'{self.usb}/Playlists/One.m3u8',
              b'#EXTM3U\n../Music/Artist/Album/1.m4a\n../Music/Artist/Album/2.m4a\n')
        pc.want(['Two'], False)
        self.assertTrue([p for p in pc.state()['pc']['not_here'] if p['name'] == 'One'][0]['on_drive'])
        out, real = {}, shutil.copyfile

        def copy(src, dst):
            if src.endswith('.m4a'):
                out[os.path.basename(src)[0]] = 'usb' if src.startswith(self.usb) else 'nas'
            return real(src, dst)

        with mock.patch.object(pc.ex.shutil, 'copyfile', copy):
            pc.sync_once()
        for n in '12':
            with open(f'{pc.LOCAL}/data/Artist/Album/{n}.m4a', 'rb') as f:
                self.assertEqual(f.read(), n.encode() * 1000)
        self.assertEqual(self.rows()['One']['state'], 'in sync')
        return out

    def test_songs_come_from_the_drive_unless_they_are_cut_off(self):
        self.assertEqual(self.copied_from(_1=b'1' * 1000, _2=b'2' * 400), {'1': 'usb', '2': 'nas'})
        self.assertTrue(os.path.exists(f'{self.usb}/Music/Artist/Album/1.m4a'))   # copied, not moved

    def test_songs_come_from_the_nas_if_the_drive_is_pulled(self):
        real = os.path.getsize

        def getsize(p):
            if str(p).startswith(self.usb) and p.endswith('1.m4a') and not pulled:
                pulled.append(p)
                raise OSError(5, 'device gone')
            return real(p)

        pulled = []
        with mock.patch.object(pc.os.path, 'getsize', getsize):
            self.assertEqual(self.copied_from(_1=b'1' * 1000, _2=b'2' * 1000), {'1': 'nas', '2': 'usb'})

    def test_songs_come_from_a_traktor_drive(self):
        pc.sync_once()
        app.job.update(running=True, error='', summary='', log=[])
        app.run_export({'One', 'Two'}, False, False, 'traktor')
        self.assertEqual(app.job['error'], '')
        shutil.rmtree(f'{pc.LOCAL}/data')
        shutil.rmtree(f'{pc.LOCAL}/playlists')
        pc.want(['One'], True)
        pc.chosen = None   # as on a fresh start, before the page has asked for the drive
        pc.sync_once()
        self.assertEqual(pc.sync['from_drive'], 2)

    def test_ticks_are_remembered(self):
        pc.want(['One'], False)
        pc.wanted[:] = []
        pc.load_wanted()
        self.assertEqual(pc.wanted, ['Two'])

    def test_ticking_and_unticking_while_downloading(self):
        pc.want(['Two'], False)
        real = shutil.copyfile

        def copy(src, dst):
            if src.endswith('1.m4a'):
                pc.want(['One'], False)
                pc.want(['Two'], True)
            return real(src, dst)

        with mock.patch.object(pc.ex.shutil, 'copyfile', copy):
            pc.sync_once()
        self.assertEqual(set(self.rows()), {'Two'})
        self.assertFalse(os.path.exists(f'{pc.LOCAL}/data/Artist/Album/2.m4a'))

    def test_nothing_is_deleted_while_the_drive_has_playlists_not_on_this_pc(self):
        write(f'{self.usb}/Music/Artist/Album/3.m4a', b'3' * 1000)
        write(f'{self.usb}/Playlists/Two.m3u8', b'#EXTM3U\n../Music/Artist/Album/3.m4a\n')
        pc.want(['Two'], False)
        for listed in (False, True):   # the NAS not seen yet / seen
            if listed:
                pc.sync_once()
            self.export(['One'], prune=True)
            self.assertIn('Two', app.job['error'])
            self.assertTrue(os.path.exists(f'{self.usb}/Music/Artist/Album/3.m4a'))
        self.export(['One'])   # a plain export is fine and leaves the other playlist alone
        self.assertEqual(app.job['error'], '')
        self.assertTrue(os.path.exists(f'{self.usb}/Playlists/Two.m3u8'))
        pc.want(['Two'], True)
        pc.sync_once()
        self.export(['One'], prune=True, remove=True)
        self.assertFalse(os.path.exists(f'{self.usb}/Music/Artist/Album/3.m4a'))


if __name__ == '__main__':
    unittest.main()


class Linux(unittest.TestCase):
    """Sticks and eject on Linux, with lsblk and udisksctl answering like on a desktop."""
    DEVICES = [
        {'path': '/dev/sda', 'rm': False, 'mountpoint': None, 'label': None, 'fstype': None, 'pkname': None},
        {'path': '/dev/sda1', 'rm': False, 'mountpoint': '/', 'label': None, 'fstype': 'ext4', 'pkname': 'sda'},
        {'path': '/dev/sdb', 'rm': True, 'mountpoint': None, 'label': None, 'fstype': None, 'pkname': None},
        {'path': '/dev/sdb1', 'rm': True, 'mountpoint': '/media/me/TESTT', 'label': 'TESTT', 'fstype': 'vfat',
         'pkname': 'sdb'},
        {'path': '/dev/sdc1', 'rm': '1', 'mountpoint': '/media/me/CARD', 'label': None, 'fstype': 'exfat',
         'pkname': 'sdc'},   # older lsblk: "1"
        {'path': '/dev/sdd1', 'rm': False, 'mountpoint': '/media/me/SSD', 'label': 'SSD', 'fstype': 'exfat',
         'pkname': 'sdd'}]   # a USB disk: not listed, like on Windows

    def setUp(self):
        self.calls = []

        def run(args, **kw):
            self.calls.append(args)
            out = json.dumps({'blockdevices': self.DEVICES}) if args[0] == 'lsblk' else ''
            return subprocess.CompletedProcess(args, 0, out, '')
        for p in (mock.patch.object(pc.os, 'name', 'posix'), mock.patch.object(pc.subprocess, 'run', run)):
            p.start()
            self.addCleanup(p.stop)

    def test_removable_drives(self):
        self.assertEqual(pc.removable_drives(), [{'root': '/media/me/TESTT', 'label': 'TESTT', 'fstype': 'FAT32'},
                                                 {'root': '/media/me/CARD', 'label': '', 'fstype': 'exFAT'}])

    def test_eject_unmounts_and_powers_off(self):
        pc.eject_volume('/media/me/TESTT')
        self.assertEqual([c[:4] for c in self.calls[1:]], [['udisksctl', 'unmount', '-b', '/dev/sdb1'],
                                                            ['udisksctl', 'power-off', '-b', '/dev/sdb']])
