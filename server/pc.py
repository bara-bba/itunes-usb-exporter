"""The exporter on a Windows or Linux PC: same page as the LXC (app.py), in its own window.

It lists the NAS playlists, downloads the ticked ones with their songs to a
folder on this PC, and exports from there to a USB drive plugged into the PC, so
exporting also works without the NAS. Playlists that are here are brought up to
date on every start. The download runs behind the window, and is retried every
minute if the NAS goes away.

A playlist replaces its older copy on the PC only once all its songs are here,
so a half-downloaded playlist is never exported.

The NAS may be at the far end of a slow VPN, so what is already here is not
checked again: unchanged playlist files are recognised by size and date, and a
song that is here stays as it is, even if its tags change on the NAS later.

Environment variables, both optional:
  EXPORTER_NAS   music share, holding data/ and playlists/   (\\\\192.168.42.61\\media\\music;
                 on Linux the folder the share is mounted at: /mnt/music)
  EXPORTER_DIR   where the copy on this PC goes              (~/Music/USB Exporter)

The window is pywebview's if that is installed, else Edge or Chrome as an app window.
"""
import ctypes
import json
import os
import shutil
import string
import subprocess
import sys
import threading
import time
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app  # noqa: E402
import export_playlists as ex  # noqa: E402
import pioneer  # noqa: E402

NAS = os.environ.get('EXPORTER_NAS') or (r'\\192.168.42.61\media\music' if os.name == 'nt' else '/mnt/music')
LOCAL = os.environ.get('EXPORTER_DIR') or os.path.join(os.path.expanduser('~'), 'Music', 'USB Exporter')
PORT = 8733
RETRY_SECONDS = 60
KEEP_FREE = 5 * 2 ** 30   # never fill this PC's disk further than this


# ------------------------------------------------------------ download ----
sync = {'state': 'syncing', 'error': '', 'at': None,
        'name': '', 'done': 0, 'total': 0, 'current': '',   # the playlist being downloaded, its songs
        'from_drive': 0,                                    # ...of which copied from the USB drive
        'names': None}                                      # playlists on the NAS; None = not listed yet
wanted = []       # ticked for download and not here yet, in that order (kept in wanted.json)
wanted_lock = threading.Lock()
drive_lock = threading.Lock()   # held while reading, exporting to or ejecting the USB drive
wake = threading.Event()


def path_map(root):
    """Absolute paths in the playlists (the share used to be Z:) -> root."""
    return ex.parse_path_map(f'Z:\\={root};{NAS}={root}')


def want(names, on):
    with wanted_lock:
        wanted[:] = [n for n in wanted if n not in names] + (list(names) if on else [])
        tmp = os.path.join(LOCAL, 'wanted.tmp')
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(wanted, f, ensure_ascii=False)
        os.replace(tmp, os.path.join(LOCAL, 'wanted.json'))


def load_wanted():
    try:
        with open(os.path.join(LOCAL, 'wanted.json'), encoding='utf-8') as f:
            wanted[:] = json.load(f)
    except (OSError, ValueError):
        wanted[:] = []


def songs_on_drive():
    """{song: file} for the songs an earlier export put on the plugged-in drive."""
    root = drive_info().get('device')
    if not root:
        return {}
    with drive_lock:
        pool = ex._scan_pool(root, ex.load_manifest(root))
    return {ex._norm(rel): os.path.join(root, path) for path, rel in pool.items()}


def fetch(src, dst, part, on_drive):
    """Gets a song that isn't here yet (copies are whole or absent, see copy_whole):
    from the USB drive if that has the same file, else from the NAS."""
    if os.path.isfile(dst):
        return
    if shutil.disk_usage(LOCAL).free < KEEP_FREE:
        raise RuntimeError(f'less than {KEEP_FREE >> 30} GB free on this PC')
    size = os.stat(src).st_size   # unlike open(), says with FileNotFoundError that the song isn't there
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    copy = on_drive.get(ex._norm(ex.drive_relpath({}, src, os.path.join(NAS, 'data'))))
    if copy:
        try:
            with drive_lock:
                # another size = cut off by an old version, or changed by DJ software
                if os.path.getsize(copy) == size:
                    ex.copy_whole(copy, dst, part)
                    sync['from_drive'] += 1
                    return
        except OSError:   # drive pulled or unreadable: the NAS has it too
            pass
    ex.copy_whole(src, dst, part)


def wait_for_export():
    while app.job['running']:
        time.sleep(0.5)


def same_file(path, st):
    """The playlist file here is the one on the NAS (st)."""
    if not os.path.isfile(path):
        return False
    have = os.stat(path)
    return have.st_size == st.st_size and abs(have.st_mtime - st.st_mtime) < 0.01


def sync_once():
    """Downloads the ticked playlists and updates the ones already here.
    Raises OSError if it could not finish."""
    nas_playlists = os.path.join(NAS, 'playlists')
    playlists, incoming = os.path.join(LOCAL, 'playlists'), os.path.join(LOCAL, '.incoming')
    part = os.path.join(incoming, 'song.part')
    nas = {}   # playlist name -> (file name, size and date, which come with the listing)
    with os.scandir(nas_playlists) as entries:
        for e in sorted(entries, key=lambda e: e.name):
            stem, ext = os.path.splitext(e.name)
            if ext.lower() in ex.PLAYLIST_EXT:
                nas.setdefault(ex.clean(stem, 'Playlist'), (e.name, e.stat()))
    if not nas:  # never take an empty answer as "all playlists were deleted"
        raise OSError(f'no playlists in {nas_playlists}')
    sync['names'] = list(nas)
    os.makedirs(playlists, exist_ok=True)
    shutil.rmtree(incoming, ignore_errors=True)
    os.makedirs(incoming)
    gone = set(os.listdir(playlists)) - {f for f, _ in nas.values()}
    if gone:   # deleted on the NAS
        wait_for_export()
        for f in gone:
            os.remove(os.path.join(playlists, f))
    if set(wanted) - set(nas):
        want(set(wanted) - set(nas), False)

    failed, seen, finished = None, {}, set()   # seen: song -> here (or really not on the NAS)
    while True:
        # looked up again every time: playlists can be ticked while others download
        here = [n for n, (f, _) in nas.items() if os.path.isfile(os.path.join(playlists, f))]
        here.sort(key=lambda n: same_file(os.path.join(playlists, nas[n][0]), nas[n][1]))   # changed ones first
        name = next((n for n in list(wanted) + here if n not in finished), None)
        if name is None:
            break
        finished.add(name)
        f, st = nas[name]
        old, new = os.path.join(playlists, f), os.path.join(incoming, f)
        is_here, unchanged = name in here, same_file(old, st)
        sync.update(name=name, done=0, total=0, current='', from_drive=0)
        if not unchanged:
            ex.copy_whole(os.path.join(nas_playlists, f), new, part)
            os.utime(new, ns=(st.st_atime_ns, st.st_mtime_ns))
        songs = []   # as paths inside the share
        for line in ex.read_text(old if unchanged else new).splitlines():
            if line.strip() and not line.startswith('#'):
                src = ex.map_playlist_line(line.strip(), nas_playlists, path_map(NAS))
                if src and os.path.normcase(src).startswith(os.path.normcase(NAS) + os.sep):
                    songs.append(os.path.relpath(src, NAS))
        sync['total'] = len(songs)
        on_drive = {} if unchanged else songs_on_drive()
        for song in songs:
            if not is_here and name not in wanted:   # unticked meanwhile
                break
            if not seen.get(song):
                wait_for_export()
                sync['current'] = os.path.splitext(os.path.basename(song))[0]
                try:
                    fetch(os.path.join(NAS, song), os.path.join(LOCAL, song), part, on_drive)
                    seen[song] = True
                except OSError as e:
                    os.listdir(nas_playlists)   # raises if it's the whole NAS that went away
                    # no such file/folder: the page lists the song as not on the NAS
                    seen[song] = isinstance(e, FileNotFoundError)
                    if not seen[song]:
                        failed = e
            sync['done'] += 1
        else:
            if not unchanged and all(seen[s] for s in songs):
                wait_for_export()
                os.replace(new, old)
            if os.path.isfile(old) and name in wanted:
                want([name], False)
    if failed:
        raise failed


def sync_loop():
    while True:
        wake.clear()
        sync.update(state='syncing', error='', name='', current='', done=0, total=0)
        try:
            sync_once()
            sync.update(state='done', at=time.strftime('%Y-%m-%dT%H:%M:%S%z'))
            wake.wait()
        except Exception as e:  # shown on the page; a dead thread would never try again
            sync.update(state='error', error=str(e))
            wake.wait(RETRY_SECONDS)


# -------------------------------------------------------------- drives ----
DRIVE_REMOVABLE = 2
chosen = None      # root of the drive exported to, e.g. 'E:\\' or '/media/me/STICK'
ejected = False
drives = []        # [{root, label, fstype}] as of the last drive_info()


def removable_drives():
    return windows_drives() if os.name == 'nt' else linux_drives()


def windows_drives():
    k32 = ctypes.windll.kernel32
    k32.SetErrorMode(1)   # no "insert a disk" popups for empty card readers
    mask, out = k32.GetLogicalDrives(), []
    for i, letter in enumerate(string.ascii_uppercase):
        root = f'{letter}:\\'
        if not mask & (1 << i) or k32.GetDriveTypeW(root) != DRIVE_REMOVABLE:
            continue
        label, fs = ctypes.create_unicode_buffer(261), ctypes.create_unicode_buffer(261)
        if k32.GetVolumeInformationW(root, label, 261, None, None, None, fs, 261):
            out.append({'root': root, 'label': label.value, 'fstype': fs.value})
    return out


def lsblk():
    """Linux block devices: [{path, rm, mountpoint, label, fstype, pkname}]."""
    out = subprocess.run(['lsblk', '-J', '-l', '-o', 'PATH,RM,MOUNTPOINT,LABEL,FSTYPE,PKNAME'],
                         capture_output=True, encoding='utf-8', check=True).stdout
    return json.loads(out)['blockdevices']


def linux_drives():
    """Mounted removable drives (USB sticks and cards; the desktop mounts them), like Windows lists them."""
    names = {'vfat': 'FAT32', 'exfat': 'exFAT', 'ntfs': 'NTFS'}
    return [{'root': d['mountpoint'], 'label': d['label'] or '', 'fstype': names.get(d['fstype'], d['fstype'] or '')}
            for d in lsblk() if str(d['rm']).lower() in ('1', 'true') and d['mountpoint']]


def drive_info():
    global chosen, ejected, drives
    drives = removable_drives()
    drive = next((d for d in drives if d['root'] == chosen), drives[0] if drives else None)
    if not drive:
        chosen = None
        return {'state': 'ejected' if ejected else 'none', 'label': '', 'fstype': ''}
    chosen, ejected = drive['root'], False
    app.CFG['USB_ROOT'] = chosen
    info = {'state': 'mounted', 'label': drive['label'] or chosen, 'fstype': drive['fstype'], 'device': chosen}
    try:
        du = shutil.disk_usage(chosen)
        info.update(free=du.free, total=du.total)
    except OSError:
        info['state'] = 'error'
    return info


def eject_volume(root):
    """Unmounts the drive and powers it off. Raises OSError if something still uses it."""
    if os.name != 'nt':
        dev = next(d for d in lsblk() if d['mountpoint'] == root)
        for args in (['unmount', '-b', dev['path']], ['power-off', '-b', '/dev/' + (dev['pkname'] or dev['path'][5:])]):
            run = subprocess.run(['udisksctl', *args, '--no-user-interaction'], capture_output=True, encoding='utf-8')
            if run.returncode and args[0] == 'unmount':   # unmounted is enough to unplug it
                raise OSError(run.returncode, run.stderr.strip() or 'udisksctl failed')
        return
    # Windows: lock, dismount, eject
    k32 = ctypes.WinDLL('kernel32', use_last_error=True)
    k32.CreateFileW.restype = ctypes.c_void_p
    k32.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
                                ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
    k32.DeviceIoControl.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32,
                                    ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_void_p]
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    # GENERIC_READ|WRITE, FILE_SHARE_READ|WRITE, OPEN_EXISTING
    h = k32.CreateFileW('\\\\.\\' + root[:2], 0xC0000000, 3, None, 3, 0, None)
    if h == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        for code in (0x00090018, 0x00090020, 0x002D4808):  # LOCK_VOLUME, DISMOUNT_VOLUME, EJECT_MEDIA
            if not k32.DeviceIoControl(h, code, None, 0, None, 0, ctypes.byref(ctypes.c_uint32()), None):
                raise ctypes.WinError(ctypes.get_last_error())
    finally:
        k32.CloseHandle(h)


def eject():
    global ejected
    with app.job_lock:
        if app.job['running']:
            return 409, {'error': 'an export is running'}
    if drive_info()['state'] == 'mounted':
        for attempt in range(6):   # Explorer or the virus scanner may hold it for a moment
            try:
                with drive_lock:
                    eject_volume(chosen)
                break
            except OSError as e:
                if attempt == 5:
                    return 409, {'error': f'Could not eject {chosen} - close the programs using it '
                                          f'and try again ({e.strerror})'}
                time.sleep(0.5)
        ejected = True
    return 200, {'state': drive_info()['state']}


# ------------------------------------------------------------- Pioneer ----
player = 'XDJ-1000'    # the one chosen on the page (kept in player.txt)


def set_player(name):
    global player
    if name in pioneer.PLAYERS:
        player = name
        with open(os.path.join(LOCAL, 'player.txt'), 'w') as f:
            f.write(name)


def load_player():
    global player
    try:
        with open(os.path.join(LOCAL, 'player.txt')) as f:
            name = f.read().strip()
    except OSError:
        return
    player = name if name in pioneer.PLAYERS else player


def export(drive, playlists, remove_others=False, prune=False, log=print, progress=None, layout=None):
    if (layout or ex.drive_layout(drive)) != 'pioneer':
        return ex.export(drive, playlists, remove_others, prune, log, progress, layout)
    reason = pioneer.blocked(drive, drive_info()['fstype'])
    if reason:
        raise OSError(reason)
    if not remove_others:   # the stick gets exactly what we pass, so pass on what it has too
        here, ticked = {p.name: p for p in app.load()}, {p.name for p in playlists}
        others = [n for n in (ex.load_pioneer(drive) or {'playlists': {}})['playlists'] if n not in ticked]
        lost = [n for n in others if n not in here]
        if lost:
            raise OSError('these playlists are on the stick but not on this PC, and would be removed: '
                          + ', '.join(lost) + '. Download them, or tick "Remove playlists"')
        playlists = playlists + [here[n] for n in others]
    return pioneer.export(drive, playlists, player, LOCAL, log, progress)


def estimate(names, layout=None):
    if drive_info()['state'] == 'mounted' and (layout or ex.drive_layout(chosen)) == 'pioneer':
        return {'bytes': pioneer.bytes_to_copy(chosen, [p for p in app.load() if p.name in names])}
    return lxc_estimate(names, layout)


def check(names):
    """Asked before a Pioneer export: why it can't be done, songs that would be converted or left out."""
    info = drive_info()
    reason = pioneer.blocked(chosen, info['fstype']) if info['state'] == 'mounted' else 'no USB drive'
    songs = [s for p in app.load() if p.name in names for s in p.songs]
    found = [] if reason else [(f'{os.path.splitext(os.path.basename(s.src))[0]} ({why})', why != 'not readable')
                               for s, why in pioneer.unplayable(songs, player)]
    return {'blocked': reason, 'convert': [t for t, readable in found if readable],
            'left_out': [t for t, readable in found if not readable]}


# ---------------------------------------------------------------- page ----
lxc_state, lxc_run_export, lxc_estimate = app.state, app.run_export, app.estimate


def state():
    out = lxc_state()
    here = {p['name'] for p in out['playlists']}
    on_drive = {p['name'] for p in out['only_on_drive']}
    names, ticked = sync['names'], list(wanted)
    out['pc'] = {
        'player': player, 'players': list(pioneer.PLAYERS), 'pioneer': os.path.isfile(pioneer.HELPER),
        'nas': NAS, 'folder': LOCAL, 'drives': drives, 'sync': {k: v for k, v in sync.items() if k != 'names'},
        'not_here': [{'name': n, 'wanted': n in ticked, 'on_drive': n in on_drive}
                     for n in sorted(set(names or []) | set(ticked), key=str.lower) if n not in here],
        # on the drive and (maybe) on the NAS, but not here: an export doesn't know their
        # songs, so it must not delete or rearrange anything on this drive
        'unknown': sorted(on_drive if names is None else on_drive & set(names))}
    return out


def run_export(names, remove_others, prune, layout):
    s = state()
    rearrange = layout and s['drive'].get('layout') and layout != s['drive']['layout']
    if s['pc']['unknown'] and (remove_others or prune or rearrange):
        with app.job_lock:
            app.job.update(running=False, error='nothing can be deleted or rearranged on this drive until these '
                                                'playlists on it are downloaded too: ' + ', '.join(s['pc']['unknown']))
        return
    with drive_lock:
        lxc_run_export(names, remove_others, prune, layout)


class Handler(app.Handler):
    def own_page(self):
        """Other websites open in a browser on this PC must not be able to use the API."""
        hosts = (f'127.0.0.1:{PORT}', f'localhost:{PORT}')
        origin = self.headers.get('Origin')
        return self.headers.get('Host') in hosts and (not origin or origin in ['http://' + h for h in hosts])

    def do_GET(self):
        if not self.own_page():
            return self._send(403, {'error': 'forbidden'})
        super().do_GET()

    def do_POST(self):
        global chosen
        if not self.own_page():
            return self._send(403, {'error': 'forbidden'})
        if self.path == '/api/sync':
            wake.set()
            return self._send(202, {'started': True})
        if self.path == '/api/want':   # {"names": [...], "on": true|false}
            body = json.loads(self.rfile.read(int(self.headers.get('Content-Length') or 0)))
            want(body['names'], body['on'])
            wake.set()
            return self._send(200, {'wanted': len(wanted)})
        if self.path in ('/api/player', '/api/check'):   # {"player": name} / {"names": [...]}
            body = json.loads(self.rfile.read(int(self.headers.get('Content-Length') or 0)))
            if self.path == '/api/player':
                set_player(body['player'])
                return self._send(200, {'player': player})
            try:
                return self._send(200, check(set(body['names'])))
            except OSError as e:
                return self._send(500, {'error': str(e)})
        if self.path == '/api/drive':   # {"root": "E:\\"}
            chosen = json.loads(self.rfile.read(int(self.headers.get('Content-Length') or 0)))['root']
            return self._send(200, {'device': drive_info().get('device')})
        super().do_POST()


class Server(ThreadingHTTPServer):
    allow_reuse_address = os.name != 'nt'   # on Windows it would let a second copy take the same port
    daemon_threads = True


def setup():
    """Points app.py at this PC instead of the container's mounts."""
    app.CFG.update(MUSIC_ROOT=LOCAL, SOURCE_ROOT=os.path.join(LOCAL, 'data'),
                   PLAYLIST_DIR=os.path.join(LOCAL, 'playlists'), USB_ROOT='',
                   FONT_DIR=os.path.join(LOCAL, 'fonts'))
    app.PATH_MAP = path_map(LOCAL)
    app.drive_info, app.eject, app.state, app.run_export = drive_info, eject, state, run_export
    app.export, app.estimate, app.LAYOUTS = export, estimate, ex.LAYOUTS + ('pioneer',)
    app.format_drive = lambda *a: (400, {'error': 'format the drive from Windows Explorer' if os.name == 'nt'
                                                  else 'format the drive with Disks or another disk tool'})
    os.makedirs(LOCAL, exist_ok=True)
    load_wanted()
    load_player()


def browser():
    if os.name != 'nt':
        return next(filter(None, map(shutil.which, ('chromium', 'chromium-browser', 'google-chrome', 'microsoft-edge'))), None)
    import winreg
    for exe in ('msedge.exe', 'chrome.exe'):
        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                path = winreg.QueryValue(hive, r'SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths' + '\\' + exe)
            except OSError:
                continue
            if os.path.isfile(path):
                return path
    return None


def has_webview():
    try:
        import webview  # noqa: F401
        return True
    except ImportError:
        return False


def open_window():
    """The page in a window of its own (no tabs or address bar); returns when it is closed."""
    if has_webview():
        import webview
        webview.create_window('USB Exporter', f'http://127.0.0.1:{PORT}/', width=1200, height=820)
        return webview.start()
    subprocess.run([browser(), f'--app=http://127.0.0.1:{PORT}/', '--window-size=1200,820',
                    '--user-data-dir=' + os.path.join(LOCAL, '.window'),   # own process, so its end = window closed
                    '--no-first-run', '--no-default-browser-check', '--disable-background-mode'])


def main():
    if not has_webview() and not browser():
        need = 'This app needs pywebview (see the README), or Microsoft Edge or Google Chrome.'
        if os.name == 'nt':
            ctypes.windll.user32.MessageBoxW(None, need, 'USB Exporter', 0x10)
        else:
            print(need, file=sys.stderr)
        return
    setup()
    try:
        server = Server(('127.0.0.1', PORT), Handler)
    except OSError:   # already running: bring up another window on it
        return open_window()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    threading.Thread(target=sync_loop, daemon=True).start()
    open_window()
    wait_for_export()   # closing the window doesn't cut an export short


if __name__ == '__main__':
    main()
