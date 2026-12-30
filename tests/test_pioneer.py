"""The Pioneer layout. The export tests run the real bin/rbx-cli(.exe) on generated click tracks."""
import json
import math
import os
import shutil
import struct
import subprocess
import unittest
import unittest.mock
import wave
import xml.etree.ElementTree as ET

from test_pc import PC, app, pc, write

import pioneer


def clicks(path, bpm, seconds=40, rate=44100):
    """A kick-like thump on every beat."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    thump = [int(26000 * math.exp(-t / 2500) * math.sin(t * 2 * math.pi * 60 / rate)) for t in range(9000)]
    data, every = [0] * (rate * seconds), rate * 60 / bpm
    for n in range(int(len(data) / every)):
        at = round(n * every)
        for i, v in enumerate(thump[:len(data) - at]):
            data[at + i] = v
    with wave.open(path, 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(struct.pack(f'<{len(data)}h', *data))


class Rules(unittest.TestCase):
    def test_what_each_player_plays(self):
        def song(codec, rate=44100):
            return {'codec': codec, 'sample_rate': rate}
        for info, player, want in (
                (song('aac'), 'XDJ-1000', ''), (song('mp3'), 'XDJ-1000', ''), (song('wav', 48000), 'XDJ-1000', ''),
                (song('wav', 96000), 'XDJ-1000', '96 kHz'), (song('wav', 96000), 'CDJ-3000', ''),
                (song('flac'), 'XDJ-1000', 'FLAC'), (song('flac'), 'XDJ-1000MK2', ''),
                (song('alac'), 'XDJ-1000', 'Apple Lossless'), (song('alac'), 'XDJ-RX3', 'Apple Lossless'),
                (song('aac', 96000), 'CDJ-3000', '96 kHz'), ({'error': 'x'}, 'CDJ-3000', 'not readable')):
            self.assertEqual(pioneer.why_not(info, player), want, (info, player))

    def test_traktor_keys(self):
        self.assertEqual([pioneer.traktor_key(k) for k in ('8B', '3B', '1B', '5A', '8A', '10A', '')],
                         [0, 1, 11, 12, 21, 23, None])


@unittest.skipUnless(os.path.isfile(pioneer.HELPER), 'bin/rbx-cli is not built')
class Export(PC):
    def setUp(self):
        super().setUp()
        shutil.rmtree(self.nas)
        for name, bpm in (('a', 120), ('b', 128), ('c', 100)):
            clicks(f'{self.nas}/data/Artist/Album/{name}.wav', bpm)
        write(f'{self.nas}/playlists/One.m3u8', b'#EXTM3U\n../data/Artist/Album/b.wav\n../data/Artist/Album/a.wav\n')
        write(f'{self.nas}/playlists/Two.m3u8', b'#EXTM3U\n../data/Artist/Album/c.wav\n')
        pc.sync_once()

    def export(self, names, remove=False, layout='pioneer'):
        app.job.update(running=True, error='', summary='', log=[])
        app.run_export(set(names), remove, False, layout)
        return app.job['error']

    def states(self):
        return {n: p['state'] for n, p in self.rows().items()}

    def helper(self, *args):
        run = subprocess.run([pioneer.HELPER, *args], capture_output=True, encoding='utf-8')
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        return run.stdout

    def test_export(self):
        self.assertEqual(self.export(['One']), '')
        self.assertEqual(self.states(), {'One': 'in sync', 'Two': 'not on drive'})
        self.assertEqual(json.loads(self.helper('validate', self.usb, '--json'))['errors'], [])
        for f in ('export.pdb', 'exportLibrary.db'):
            self.assertTrue(os.path.isfile(f'{self.usb}/PIONEER/rekordbox/{f}'))
        order = [os.path.basename(p) for p in pioneer.ex.load_pioneer(self.usb)['playlists']['One']]
        self.assertEqual(order, ['b.wav', 'a.wav'])
        bpm = json.loads(self.helper('analyse', f'{pc.LOCAL}/data/Artist/Album/b.wav'))['bpm']
        self.assertAlmostEqual(bpm, 128, delta=0.5)
        # the same playlist for Traktor, with the stick's tempo and beat grid (made on Windows only)
        if os.name == 'nt':
            entries = ET.parse(f'{self.usb}/Traktor/One.nml').getroot().find('COLLECTION').findall('ENTRY')
            b = next(e for e in entries if e.find('LOCATION').get('FILE') == 'b.wav')
            self.assertEqual(b.get('LOCK'), '1')
            self.assertAlmostEqual(float(b.find('TEMPO').get('BPM')), 128, delta=0.5)
            self.assertEqual(b.find('CUE_V2').get('TYPE'), '4')
        else:
            self.assertFalse(os.path.exists(f'{self.usb}/Traktor'))

        # another playlist is added to the stick; "Remove playlists" makes it the only one
        self.assertEqual(self.export(['Two']), '')
        self.assertEqual(self.states(), {'One': 'in sync', 'Two': 'in sync'})
        self.assertEqual(self.export(['Two'], remove=True), '')
        self.assertEqual(self.states(), {'One': 'not on drive', 'Two': 'in sync'})
        self.assertEqual(json.loads(self.helper('validate', self.usb, '--json'))['errors'], [])
        self.assertEqual([f for _, _, fs in os.walk(f'{self.usb}/Contents') for f in fs], ['c.wav'])
        if os.name == 'nt':
            self.assertEqual(os.listdir(f'{self.usb}/Traktor'), ['Two.nml'])

    def test_songs_the_player_cannot_play_are_converted(self):
        for player, rate in (('CDJ-3000', 96000), ('XDJ-1000', 48000)):
            shutil.rmtree(self.usb)
            os.makedirs(self.usb)
            clicks(f'{pc.LOCAL}/data/Artist/Album/c.wav', 100, 20, 96000)
            with unittest.mock.patch.object(pc, 'player', player):
                self.assertEqual(self.export(['Two']), '')
            song, = pioneer.ex.load_pioneer(self.usb)['files']
            self.assertEqual(json.loads(self.helper('probe', f'{self.usb}/{song}'))['sample_rate'], rate)
            self.assertEqual(self.states()['Two'], 'in sync')

    def test_layouts_do_not_mix(self):
        self.assertEqual(self.export(['Two']), '')
        for layout in ('mixxx', 'traktor'):
            self.assertIn('Pioneer stick', self.export(['One'], layout=layout))
        self.assertEqual(self.states(), {'One': 'not on drive', 'Two': 'in sync'})

    def test_other_sticks_are_left_alone(self):
        write(f'{self.usb}/PIONEER/rekordbox/export.pdb', b'made by rekordbox')
        self.assertIn('rekordbox', self.export(['One']))
        with open(f'{self.usb}/PIONEER/rekordbox/export.pdb', 'rb') as f:
            self.assertEqual(f.read(), b'made by rekordbox')
        shutil.rmtree(f'{self.usb}/PIONEER')
        self.assertEqual(self.export(['One'], layout='mixxx'), '')
        self.assertIn('Mixxx', self.export(['One']))
        self.assertIn('FAT32', pioneer.blocked(self.usb, 'exFAT'))

    def test_songs_come_back_from_a_pioneer_stick(self):
        self.assertEqual(self.export(['One']), '')
        shutil.rmtree(f'{pc.LOCAL}/data')
        shutil.rmtree(f'{pc.LOCAL}/playlists')
        self.assertIn('would be removed', self.export([]))
        pc.want(['One'], True)
        pc.sync_once()
        self.assertEqual(pc.sync['from_drive'], 2)


for name in [n for n in dir(PC) if n.startswith('test_')]:   # only its setUp and helpers are wanted here
    setattr(Export, name, None)
del PC   # or unittest would run its tests from this module again

if __name__ == '__main__':
    unittest.main()
