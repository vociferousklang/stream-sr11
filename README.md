# Tonearm for SR11

A Mac app for browsing and playing the music stored in a FiiO SR11 network
streamer, over your own home network.

**Unofficial.** This project is not made, supported or approved by FiiO. "FiiO"
and "SR11" are used only to say which device the app works with. It does not
change the SR11's firmware.

## Status

Early development. There is no release to download yet. The app includes its own
Python, so nothing else has to be installed to run it, and reads the music
library from the SR11 itself.

It has been developed against one SR11. Other firmware versions, large
libraries and other home networks are untested.

## Requirements

- A Mac with Apple silicon and macOS 14 or later
- To build it: Xcode's command line tools
- A FiiO SR11 on the same network, with music on its own storage
- FiiO Control, and any other app using the SR11, closed while Tonearm connects

## Build

First download the Python, Pillow and Mutagen that go inside the app, about
29 MB. Each file is checked against its published fingerprint and kept in
`macos/vendor`. The Mac's own Python is not changed.

```bash
macos/fetch_python.sh
```

Then build:

```bash
macos/build_app.sh
```

This runs the Mac tests and creates `macos/build/Tonearm for SR11.app`. It does
not install or open it. The app is not notarized by Apple.

To make the disk image that people download, in `dist`:

```bash
macos/make_installer.sh
```

The install steps, including Apple's warning about apps it has not checked, are
in [Read Me First](macos/installer/Read%20Me%20First.txt).

## Read your music library

Open the app and choose **Find My SR11**. The app listens for the SR11 on your
network; you can also type its address. If macOS asks about your local network,
choose **Allow**. Then choose **Read My Music**. This only
reads the music lists; it does not play or change anything. A few thousand songs
take several minutes. Nothing is saved until the whole list has been read, so a
scan that is cancelled or interrupted leaves your library as it was.

After adding or removing music, choose **Library > Scan SR11 Again**. Disconnect
first: the SR11 takes one connection at a time.

If your router gives the SR11 a new address, choose **Library > Find My SR11**.
The app compares some songs to check that it is the same SR11, so no new scan is
needed. The app keeps one SR11's library at a time.

If two albums have exactly the same name, the SR11 cannot tell them apart, and
the app shows their songs together.

## Run the tests

None of the tests contact an SR11.

```bash
macos/vendor/python/bin/python3 -B -m unittest discover -s tests
```

```bash
cd macos && swift test
```

To try scanning without an SR11, start a pretend one with an invented library
and choose `127.0.0.1` in the app. It is announced on this Mac only:

```bash
macos/vendor/python/bin/python3 -B -m tests.fake_sr11 --songs 3000 --delay 0.02
```

## Your data and privacy

- The library, favourites, history and safety log stay on your Mac, in
  `~/Library/Application Support/Tonearm for SR11`.
- The app talks to the SR11 directly on your network. It has no accounts,
  analytics or tracking.
- Looking up cover art sends artist, album and sometimes track names to
  MusicBrainz, the Cover Art Archive and Apple's iTunes Search.
- The safety log records commands that were sent to the SR11 but not confirmed,
  so that the app never repeats one blindly. Do not delete it.

## Licence

Copyright © 2026 Vociferous Klang. Free software under the GNU General Public
License, version 3 or (at your option) any later version. See
[LICENSE](LICENSE). It comes with no warranty. Other people's software included in
the app is listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
