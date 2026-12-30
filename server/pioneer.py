"""Pioneer layout: a USB stick that CDJ/XDJ players read like one from rekordbox.

bin/rbx-cli.exe (our fork of github.com/lorenzobersano/rbx-cli, GPL, built on
rbxport) analyses the songs and writes Contents/ and PIONEER/. The database is
the same for every player; the chosen player decides which songs go on it as AIFF
copies, because it can't play them as they are.

The stick holds exactly the playlists of the last export. What we put there is
recorded in .exporter/pioneer.json, so a stick made by rekordbox is never touched.

Traktor/<playlist>.nml on the stick gives Traktor the same playlists, tempo, key,
beat grid and cues (Playlists > right-click > Import Playlist Directory).
"""
import ctypes
import json
import os
import re
import shutil
import struct
import subprocess
import tempfile
import uuid
from xml.sax.saxutils import quoteattr

import export_playlists as ex

HELPER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'bin',
                      'rbx-cli.exe' if os.name == 'nt' else 'rbx-cli')
NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)

# From the players' manuals, collected in github.com/joeselway/Pioneer-DJ-File-Formats.
# All play MP3, and AAC up to 48 kHz. player: (highest WAV/AIFF rate, FLAC, Apple Lossless)
PLAYERS = {
    'XDJ-1000': (48000, False, False), 'XDJ-1000MK2': (48000, True, True), 'XDJ-700': (48000, False, False),
    'CDJ-3000': (96000, True, True), 'CDJ-2000NXS2': (96000, True, True), 'CDJ-TOUR1': (96000, True, True),
    'CDJ-2000NXS': (48000, False, False), 'CDJ-900NXS': (48000, False, False), 'CDJ-2000': (48000, False, False),
    'CDJ-900': (48000, False, False), 'OPUS-QUAD': (96000, True, True), 'XDJ-XZ': (48000, True, False),
    'XDJ-RX3': (48000, True, False), 'XDJ-RR': (48000, False, False), 'XDJ-RX2': (48000, False, False),
    'XDJ-RX': (48000, False, False), 'XDJ-R1': (48000, False, False), 'XDJ-AERO': (48000, False, False),
}


def why_not(info, player):
    """Why this player can't play a song ('' = it can). info: a line of `rbx-cli probe`."""
    rate, flac, alac = PLAYERS[player]
    codec = info.get('codec')
    if info.get('error') or codec not in ('mp3', 'aac', 'wav', 'aiff', 'flac', 'alac'):
        return 'not readable'
    if (codec == 'flac' and not flac) or (codec == 'alac' and not alac):
        return 'FLAC' if codec == 'flac' else 'Apple Lossless'
    limit = 48000 if codec in ('mp3', 'aac') else rate
    if (info.get('sample_rate') or 0) > limit:
        return f'{info["sample_rate"] / 1000:g} kHz'
    return ''


def probe(paths):
    """{path: a line of `rbx-cli probe`} (codec, sample_rate, ...)."""
    out = {}
    for i in range(0, len(paths), 100):   # a command line holds about 32000 characters
        part = paths[i:i + 100]
        run = subprocess.run([HELPER, 'probe', *part], capture_output=True, encoding='utf-8', creationflags=NO_WINDOW)
        if run.returncode:
            raise OSError(run.stderr.strip() or 'the songs could not be checked')
        out.update(zip(part, map(json.loads, run.stdout.splitlines())))
    return out


def unplayable(songs, player):
    """[(song, reason)] for the songs this player can't play."""
    songs = list({s.src: s for s in songs}.values())
    infos = probe([s.src for s in songs])
    return [(s, why_not(infos[s.src], player)) for s in songs if why_not(infos[s.src], player)]


def converted(song, folder, log):
    """An AIFF copy (with its tags) of a song the player can't play, made once and kept in folder."""
    copy = os.path.join(folder, 'converted', os.path.splitext(song.rel)[0] + '.aiff')
    if not os.path.isfile(copy) or os.path.getmtime(copy) < os.path.getmtime(song.src):
        log('convert  ' + os.path.basename(song.rel))
        os.makedirs(os.path.dirname(copy), exist_ok=True)
        part = copy[:-5] + '.part.aiff'
        if os.path.exists(part):
            os.remove(part)
        run = subprocess.run([HELPER, 'convert', song.src, part], capture_output=True, encoding='utf-8', creationflags=NO_WINDOW)
        if run.returncode:
            raise OSError(f'{os.path.basename(song.rel)} could not be converted: {run.stderr.strip()}')
        os.replace(part, copy)
    return copy


def blocked(drive, fstype):
    """Why this stick can't get the Pioneer layout ('' = it can)."""
    if not os.path.isfile(HELPER):
        return f'bin/{os.path.basename(HELPER)} is missing - build it first (see the README)'
    if fstype.upper() not in ('FAT32', 'FAT'):
        return f'the stick is {fstype}, and this needs FAT32: format it as FAT32 first'
    layout = ex.drive_layout(drive)
    if layout == 'pioneer':
        return ''
    if layout:
        return f'the stick is in the {layout.capitalize()} layout: format it or use another one for Pioneer'
    if any(os.path.exists(os.path.join(drive, d)) for d in ('PIONEER', '.PIONEER', 'Contents')):
        return 'the stick has a library made by rekordbox or another program, which this would overwrite'
    return ''


def bytes_to_copy(drive, playlists):
    have = {ex._norm(f['rel']) for f in (ex.load_pioneer(drive) or {'files': {}})['files'].values()}
    new = {s.src for p in playlists for s in p.songs if ex._norm(s.rel) not in have}
    return sum(os.path.getsize(src) for src in new)


def export(drive, playlists, player, folder, log, progress):
    """Makes the stick hold exactly these playlists. folder: where this PC keeps the
    songs' analysis and the cues set on players. Returns a summary."""
    need, free = bytes_to_copy(drive, playlists), shutil.disk_usage(drive).free
    if need > free:
        raise OSError(f'not enough space on {drive}: needs {need >> 20} MB, {free >> 20} MB free')
    if ex.load_pioneer(drive) is None:   # first, so a first export cut short can be repeated
        ex.save_pioneer(drive, {'files': {}, 'playlists': {}})
    songs = [s for p in playlists for s in p.songs]
    paths = {s.src: os.path.abspath(s.src) for s in songs}
    paths.update({s.src: os.path.abspath(converted(s, folder, log)) for s, why in unplayable(songs, player)
                  if why != 'not readable'})
    with tempfile.TemporaryDirectory() as tmp:
        lists = os.path.join(tmp, 'lists')
        os.mkdir(lists)
        for p in playlists:
            with open(os.path.join(lists, p.name + '.m3u8'), 'w', encoding='utf-8') as f:
                f.write('\n'.join(paths[s.src] for s in p.songs) + '\n')
        args = [HELPER, 'export', '--m3u', lists, drive, '--root', 'standard',
                '--cache', os.path.join(folder, 'analysis'), '--cues', os.path.join(folder, 'cues')]
        if player == 'XDJ-R1':
            args.append('--xdj-r1')
        error = ''
        with open(os.path.join(tmp, 'report.json'), 'w+', encoding='utf-8') as out:
            with subprocess.Popen(args, stdout=out, stderr=subprocess.PIPE, encoding='utf-8', errors='replace',
                                  creationflags=NO_WINDOW) as run:
                for line in run.stderr:
                    line = line.strip()
                    step = re.match(r'\[(\d+)/(\d+)\] (.*)', line)
                    stage = re.match(r'export: ([\w-]+) (\d+)/(\d+) ?(.*)', line)
                    if step:
                        progress(int(step[1]), int(step[2]))
                        log('analyse  ' + step[3])
                    elif stage:
                        if int(stage[3]):
                            progress(int(stage[2]), int(stage[3]))
                        if stage[1] == 'copying':
                            log('copy  ' + stage[4])
                        elif not int(stage[3]):   # a step for the whole stick
                            log(stage[1])
                    elif line:
                        error = line.removeprefix('error: ')
                        log(line)
            if run.returncode:
                raise OSError(error or 'the Pioneer export stopped')
            out.seek(0)
            report = json.load(out)
    if not report['verify_ok']:
        raise OSError('the stick did not pass the check after the export - export again')

    where = {os.path.normcase(src): path.lstrip('/') for src, path in report['files'].items()}
    files, lists = {}, {}
    for p in playlists:
        lists[p.name] = []
        for s in p.songs:
            path = where.get(os.path.normcase(paths[s.src]))
            if path:
                files[path] = {'rel': s.rel.replace('\\', '/'), 'size': os.path.getsize(os.path.join(drive, path))}
                lists[p.name].append(path)
    ex.save_pioneer(drive, {'files': files, 'playlists': lists})
    tags = {os.path.normcase(src): t for src, t in report['tags'].items()}
    write_traktor(drive, lists, {where.get(os.path.normcase(p)): tags.get(os.path.normcase(p)) for p in paths.values()})
    failed = len(paths) - len(files)
    return (f'{len(playlists)} playlists (Pioneer, {player}): {len(files)} songs on the stick, '
            f'{report["bytes_copied"] >> 20} MB copied' + (f', {failed} songs could not be exported' if failed else ''))


def analysis_on_stick(drive):
    """{stick path: (beats, cues)} from the stick's ANLZ files. beats: [(beat in bar, ms)];
    cues: [(hot cue: 0 = memory cue, 1 = A..., ms, loop end ms or None)]."""
    out = {}
    for folder, _, names in os.walk(os.path.join(drive, 'PIONEER', 'USBANLZ')):
        if 'ANLZ0000.DAT' not in names:
            continue
        with open(os.path.join(folder, 'ANLZ0000.DAT'), 'rb') as f:
            b = f.read()
        path, beats, cues = None, [], []
        o = struct.unpack('>I', b[4:8])[0]
        while o + 12 <= len(b):
            tag, head, size = b[o:o + 4], *struct.unpack('>II', b[o + 4:o + 12])
            if size < 12:
                break
            if tag == b'PPTH':
                n = struct.unpack('>I', b[o + 12:o + 16])[0]
                path = b[o + 16:o + 16 + n].decode('utf-16-be').rstrip('\0').lstrip('/')
            elif tag == b'PQTZ':
                n = struct.unpack('>I', b[o + 20:o + 24])[0]
                beats = [struct.unpack('>HHI', b[o + head + 8 * i:o + head + 8 * i + 8])[0::2] for i in range(n)]
            elif tag == b'PCOB':
                e = o + head
                while e < o + size and b[e:e + 4] == b'PCPT':
                    hot, kind, ms, end = (struct.unpack('>I', b[e + 12:e + 16])[0], b[e + 28],
                                          *struct.unpack('>II', b[e + 32:e + 40]))
                    cues.append((hot, ms, end if kind == 2 else None))
                    e += struct.unpack('>I', b[e + 8:e + 12])[0]
            o += size
        if path:
            out[path] = (beats, cues)
    return out


def volume_id(drive):
    """The volume serial as Traktor writes it on Windows ('20c78e0a'), or ''."""
    serial = ctypes.c_uint32()
    if not ctypes.windll.kernel32.GetVolumeInformationW(drive[:2] + '\\', None, 0, ctypes.byref(serial), None, None, None, 0):
        return ''
    return f'{serial.value:08x}'


def traktor_key(camelot):
    """Traktor's MUSICAL_KEY value (C = 0 ... B = 11, Cm = 12 ... Bm = 23) of a Camelot key, or None."""
    m = re.fullmatch(r'(\d+)([AB])', camelot or '')
    if not m:
        return None
    n = int(m[1])
    return (n - 8) * 7 % 12 if m[2] == 'B' else 12 + (n - 5) * 7 % 12


def write_traktor(drive, lists, tags):
    """Writes Traktor/<playlist>.nml for each of the stick's playlists, replacing the ones
    there. lists: {name: [stick paths]}; tags: {stick path: {'title', 'artist', 'key' (Camelot), 'bpm'}}.
    The analysis is locked, so Traktor keeps it instead of analysing again when a song loads.
    Only on Windows: the files name the stick's drive letter, which isn't known elsewhere."""
    folder = os.path.join(drive, 'Traktor')
    for old in os.listdir(folder) if os.path.isdir(folder) else []:
        if old.lower().endswith('.nml'):
            os.remove(os.path.join(folder, old))
    if os.name != 'nt':
        return
    analysis = analysis_on_stick(drive)
    volume, volume_serial = drive[:2].upper(), volume_id(drive)
    songs = sorted({p for paths in lists.values() for p in paths})
    infos = probe([os.path.join(drive, p) for p in songs if p.lower().endswith(('.m4a', '.mp4'))])
    # AAC starts with 2112 samples of encoder delay: the players skip it, Traktor counts it.
    delay = {p: 2112000 / i['sample_rate'] for p, i in ((p, infos.get(os.path.join(drive, p), {})) for p in songs)
             if i.get('codec') == 'aac' and i.get('sample_rate')}

    def entry(path):
        t = tags.get(path) or {}
        shift = delay.get(path, 0)
        folder, name = path.rsplit('/', 1)
        x = [f'<ENTRY LOCK="1" TITLE={quoteattr(t.get("title", ""))} ARTIST={quoteattr(t.get("artist", ""))}>'
             f'<LOCATION DIR={quoteattr("/:" + folder.replace("/", "/:") + "/:")} FILE={quoteattr(name)} '
             f'VOLUME="{volume}" VOLUMEID="{volume_serial}"></LOCATION>']
        bpm = t.get('bpm')
        if bpm:
            x.append(f'<TEMPO BPM="{bpm:.6f}" BPM_QUALITY="100.000000"></TEMPO>')
        if traktor_key(t.get('key')) is not None:
            x.append(f'<MUSICAL_KEY VALUE="{traktor_key(t["key"])}"></MUSICAL_KEY>')
        beats, cues = analysis.get(path, ([], []))
        downbeat = next((ms for n, ms in beats if n == 1), None)
        if bpm and downbeat is not None:
            x.append(f'<CUE_V2 NAME="AutoGrid" DISPL_ORDER="0" TYPE="4" START="{downbeat + shift:.6f}" LEN="0.000000" '
                     f'REPEATS="-1" HOTCUE="-1"><GRID BPM="{bpm:.6f}"></GRID></CUE_V2>')
        for hot, ms, end in cues:
            length = end - ms if end is not None else 0
            x.append(f'<CUE_V2 NAME="n.n." DISPL_ORDER="0" TYPE="{5 if end is not None else 0}" START="{ms + shift:.6f}" '
                     f'LEN="{length:.6f}" REPEATS="-1" HOTCUE="{hot - 1 if hot else -1}"></CUE_V2>')
        return ''.join(x) + '</ENTRY>'

    os.makedirs(folder, exist_ok=True)
    for name, paths in lists.items():
        rows = ''.join(f'<ENTRY><PRIMARYKEY TYPE="TRACK" KEY={quoteattr(volume + "/:" + p.replace("/", "/:"))}>'
                       '</PRIMARYKEY></ENTRY>' for p in paths)
        nml = ('<?xml version="1.0" encoding="UTF-8" standalone="no" ?>\n'
               '<NML VERSION="20"><HEAD COMPANY="www.native-instruments.com" PROGRAM="Traktor Pro 4"></HEAD>\n'
               f'<COLLECTION ENTRIES="{len(set(paths))}">' + '\n'.join(map(entry, sorted(set(paths)))) + '</COLLECTION>\n'
               '<PLAYLISTS><NODE TYPE="FOLDER" NAME="$ROOT"><SUBNODES COUNT="1">'
               f'<NODE TYPE="PLAYLIST" NAME={quoteattr(name)}><PLAYLIST ENTRIES="{len(paths)}" TYPE="LIST" '
               f'UUID="{uuid.uuid4().hex}">{rows}</PLAYLIST></NODE></SUBNODES></NODE></PLAYLISTS>\n</NML>\n')
        target = os.path.join(folder, ex.folder_name(name) + '.nml')
        with open(target + '.part', 'w', encoding='utf-8') as f:
            f.write(nml)
        os.replace(target + '.part', target)
