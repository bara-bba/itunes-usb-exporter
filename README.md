---
type: snapshot
status: active
area: dj
tags: [dj, mixxx, itunes, usb, playlists]
created: 2026-10-10
updated: 2026-10-18
---

# iTunes → USB Exporter

Copies the songs of your playlists onto a USB drive, keeping the NAS
`Artist/Album/file` layout, and writes one `.m3u8` per playlist. The drive is
then plugged into the headless Pi from [[push-mixxx]], which mirrors those
playlists into Mixxx.

Two ways to run it:

- **Proxmox LXC (main way):** a web page served from a container on the server
  that also hosts the NAS. It reads the M3U playlists straight from the NAS and
  writes to a USB drive plugged into the server, so nothing goes through a PC.
- **PC (Windows or Linux), from the NAS:** the same page in its own window, with the
  drive plugged into the PC. Double-click `USB Exporter.pyw`.
- **Windows, from iTunes:** desktop GUI / command line reading iTunes' library XML.

## Proxmox LXC

On the Proxmox host shell, as root:

```bash
bash -c "$(curl -fsSL https://raw.githubusercontent.com/bara-bba/itunes-usb-exporter/main/install/usb-exporter.sh)"
```

The script asks for the container settings, the NAS NFS share (it lists the
exports) and then which USB port to use: plug a drive into it (e.g. the front
port) when asked and that physical port is remembered. It then:

- creates an **unprivileged** Debian 12 LXC (tag `usb-exporter`) running the web UI on port 8080;
- mounts the NFS share read-only on the host (`/mnt/usb-exporter/music`) and passes it in as `/mnt/music`;
- installs a udev rule + services on the host that mount any drive plugged into
  that port at `/mnt/usb-exporter/usb` (vfat/exFAT/NTFS, owned by the container's
  root) and propagate it into the container as `/mnt/usb`;
- wires the page's **Eject** and **Format** buttons to the host (the container
  writes a request file, `usb-exporter-eject.path` / `usb-exporter-format.path`
  run the action). Format only ever touches the disk mounted from the chosen
  port: it wipes it, makes one partition and formats it FAT32 or exFAT with the
  name you give, then mounts it again. You confirm by typing the drive's current name.

Run the same command again to **update** (it finds the container by its tag);
inside the container, `update [branch|tag]` does the app part only.

The page's titles use the TAN Spring font if `/etc/usb-exporter/fonts/TAN-SPRING.otf`
exists in the container (Arial otherwise). The font is commercial, so it's not in
this repo: copy your own licensed file there.

## Drive layouts: Mixxx or Traktor

Each drive is in one layout, chosen under the playlist table (**Layout**):

| Layout | On the drive | Use |
|---|---|---|
| Mixxx (Pi) | `Music/Artist/Album/song` + `Playlists/<name>.m3u8` | the push-mixxx Pi imports the playlists automatically |
| Traktor | one folder per playlist at the drive root, songs directly inside, no playlist files | browse the folders in Traktor's Explorer |

Switching a drive to the other layout **moves** the files already on it (a
rename on the drive, nothing downloaded again); only songs it doesn't have yet,
and extra copies of a song that is in several playlists (Traktor: each folder
is complete), are copied. Songs no ticked playlist uses go to `Unsorted/`
(Traktor) or stay in `Music/` (Mixxx); "Delete songs no playlist uses" deletes
them instead. In the Traktor layout, folders of playlists you didn't tick are
left as they are unless "Remove playlists ... not ticked" is on.

`.exporter/manifest.json` on the drive records which song every file is, so
in sync / differs work in both layouts and files can be moved instead of
re-copied. Command line: `--layout mixxx|traktor`.

## Repos, releases and auto-deploy

Developed on Gitea (`http://192.168.42.73:3000/bara-bba/itunes-usb-exporter`);
every push is mirrored to GitHub (`bara-bba/itunes-usb-exporter`) by
`.gitea/workflows/mirror.yaml`, using a write deploy key for this repo only
(private half in the Gitea Actions secret `MIRROR_SSH_KEY`).

Push a tag like `v0.3.0` to Gitea: `.gitea/workflows/deploy.yaml` runs the checks
on the act_runner inside the container (label `usb-exporter`, host mode, see
`install/setup-runner.sh`) and, if they pass, deploys that tag there (`update v0.3.0`).

    git tag -a v0.3.0 -m "..." && git push origin v0.3.0

Why the host mounts the drive: an unprivileged container may use a block device
but the kernel won't let it mount one. Passing the device in and mounting it with
FUSE works for exFAT/NTFS but not reliably for FAT32, the usual format.

The page (open `http://<container-ip>:8080`, also from a phone; installable as an
app, same look and nav bar as music-sync: Playlists / Drive / System) shows each NAS
playlist with its state on the plugged-in drive (in sync / differs / not on
drive / only on drive) with the songs behind each difference, songs the NAS
doesn't have, how much will be copied vs the free space, Export with progress,
Eject and Format. Playlist paths like `Z:\data\Artist\Album\song.m4a` are mapped with
`PATH_MAP` (`Z:\=/mnt/music`), case differences are tolerated. Settings live in
`/etc/usb-exporter.env` in the container; host settings in `/etc/usb-exporter/host.conf`.

Requirements on the NAS: an NFS export of the music share that allows the
Proxmox host's IP, readable by everyone (or mapped to a user that can read it).

## PC (Windows or Linux), from the NAS

Double-click `USB Exporter.pyw` (on Linux: `python3 "USB Exporter.pyw"`, or the menu entry
below). It needs Python 3 and [pywebview](https://pywebview.flowrl.com) for the window:

- Windows: `python -m pip install --user pywebview` (it uses Edge's WebView2, which
  Windows 10 and 11 have). Without pywebview the page opens in Edge or Chrome as an app
  window instead.
- Linux (Ubuntu, Debian, Mint): `sudo apt install python3-webview python3-gi
  gir1.2-webkit2-4.1 udisks2`. Mount the NAS share (SMB or NFS) and set
  `EXPORTER_NAS` to that folder, `/mnt/music` by default. Menu entry:
  `~/.local/share/applications/usb-exporter.desktop` with
  `Exec=python3 "/path/to/USB Exporter.pyw"`, `Name=USB Exporter`, `Type=Application`
  and `Icon=/path/to/server/static/icon.svg`.

- The table lists every NAS playlist. Ticking one downloads it and its songs to
  `Music\USB Exporter` in your user folder, behind the window, and ticks it for
  export; **Download all** gets the rest. Ticks are remembered, and the download goes
  on where it stopped if the NAS goes away (it tries again every minute).
- Songs that an earlier export put on the plugged-in drive are copied from there
  instead of downloaded (**Copy N from the drive** does it for all its playlists). The
  drive keeps them. A song whose size differs from the NAS one is downloaded: it was
  cut off, or DJ software changed it. The NAS must be reachable for that check.
- Exports use the copy on this PC, so they work without the NAS. Playlists that are
  here are brought up to date on every start.
- A playlist can be exported once all its songs are here. While the drive has NAS
  playlists that aren't on this PC, the delete options and changing its layout are off.
- Songs already here are not checked again, even if their tags change on the NAS
  (delete the song from the folder to get it again). To drop a playlist from this PC,
  delete its file in the folder's `playlists`; songs stay in `data` until you delete
  them. Downloading stops when less than 5 GB is free.
- Only removable drives are listed (USB sticks and cards, not USB SSDs or hard disks).
  Format them from Windows Explorer, or on Linux with Disks. On Linux the desktop
  mounts them; **Eject** unmounts and powers off the stick with `udisksctl`.
- `EXPORTER_NAS` / `EXPORTER_DIR` change the share and the folder (see `server/pc.py`).

### Pioneer CDJ / XDJ

Only in this version: **Layout > Pioneer** makes a stick that the players read like one
from rekordbox, with BPM, beat grid, key, waveforms and covers. Pick your player next to
it: songs yours can't play (FLAC or Apple Lossless on an XDJ-1000, for example) go on the
stick as AIFF copies. You are told which, and the originals are not touched.

- The stick must be FAT32. Windows Explorer only offers that up to 32 GB; the Proxmox
  page's **Format** does it for bigger ones.
- New songs are analysed the first time, then remembered in `Music\USB Exporter\analysis`.
- A stick is either Pioneer or Mixxx/Traktor; format it to change. Sticks made by
  rekordbox are refused, so nothing on them is overwritten.
- The same stick works in **Mixxx** (2.3 or newer: its Rekordbox section in the library
  reads the playlists, grid, key and cues) and in **Traktor**: `Traktor\` on the stick
  has one `.nml` per playlist with the same BPM, key, beat grid and cues, locked so
  Traktor doesn't analyse them again. In Traktor: Playlists > right-click > **Import
  Playlist Directory** > the stick's `Traktor` folder, and answer **File** when asked
  which tags to use. The files name the stick's drive letter at export time, so import
  them on a PC where it gets the same letter. Sticks made on Linux have no Traktor files,
  because Linux doesn't know the letter Windows will give the stick. Traktor writes its own tags into a song
  when you load it, and the next Pioneer export copies such songs again.
- It needs `bin/rbx-cli.exe` (Linux: `bin/rbx-cli`), built from our changed copy of
  [rbx-cli](https://github.com/lorenzobersano/rbx-cli) (GPL, based on
  [rbxport](https://github.com/chrisle/rbxport)) with `cargo build --release`. On Windows
  that needs Rust, the Visual Studio C++ build tools and
  [Strawberry Perl](https://strawberryperl.com); on Linux Rust, gcc, make and perl
  (`sudo apt install build-essential perl pkg-config rustup && rustup default stable`).
  The program is not in this repo; without it only this layout is off.

Tests: `python -m unittest discover tests` (on Linux, if `/tmp` is a small RAM disk, put
`TMPDIR=~/tmp` in front: the download stops below 5 GB free).

## GUI (Windows)

```bash
pythonw gui.py
```

- Lists your iTunes playlists with a tick box each. Against the drive picked under
  **Compare with**, each one shows **in sync** (green), **differs** (orange, with
  `+N in iTunes` / `-N only on drive` / `order changed` / `N songs missing on drive`),
  **not on drive**, or, greyed out, **only on drive** (not in iTunes any more).
  Playlists already on that drive start ticked.
- **Export to** lists every removable drive (label, free space); tick several to
  export to all of them. **Add folder…** for any other target.
- Options (off by default, confirmed before running): remove playlists on the drive
  that aren't ticked; delete songs no playlist on the drive uses.
- Export runs in the background with a progress bar and log, and stops before
  copying if a drive doesn't have enough free space.

## Command line

```bash
python export_playlists.py --list                       # your iTunes playlists
python export_playlists.py E:\ --list                   # ...and their state on drive E:
python export_playlists.py E:\                          # export all of them
python export_playlists.py E:\ --playlist "Friday set"  # only some (repeatable)
python export_playlists.py E:\ --prune                  # also delete songs no playlist uses
```

Python 3 standard library only. Re-running is incremental: songs already on
the drive with the same size are skipped.

- Reads `%USERPROFILE%\Music\iTunes\iTunes Music Library.xml` (`--library` to override).
  iTunes built-ins (Library, Music, Films, Podcasts...) and playlist folders are ignored.
- Songs under `--source-root` (default `\\truenas\media\music\data`) keep their
  relative path; others go to `Album Artist (or Artist)/Album/file` from their iTunes tags.
- Characters FAT32/exFAT reject (`<>:"/\|?*`) become `_`.

## Drive layout (shared contract with push-mixxx)

```
<drive>/
  Music/Artist/Album/song.m4a     songs, copied by this tool
  Playlists/<name>.m3u8           UTF-8, #EXTM3U/#EXTINF, paths relative to the
                                  playlist file: ../Music/Artist/Album/song.m4a
  .mixxx/                         the drive's Mixxx library, made/managed by the Pi
```

A full export (no `--playlist`) makes `Playlists/` match iTunes exactly:
`.m3u8`/`.m3u` files for playlists that no longer exist are deleted. On the Pi,
`push-mixxx/usb/import_playlists.py` mirrors that folder into locked Mixxx
playlists on every Mixxx start (playlist names are cut to 48 characters).
Other folders on the drive (e.g. a Rekordbox `Contents/`) are never touched.

## Open items

- Format is untested on real hardware (written 2026-10-24); install, USB mount,
  propagation and Eject were verified on pve (CT 116, Lexar on the front port). The web app and the
  M3U reader were tested against the real NAS playlists (10 playlists, all songs found).
- Windows GUI: iTunes needs the NAS songs in its library before they can be in playlists.

## Related

- [[push-mixxx]] — Pi side: USB auto-mount, per-drive library, playlist import
