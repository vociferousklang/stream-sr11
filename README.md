# Tonearm for SR11

A Mac app for browsing and playing the music stored in a FiiO SR11 network
streamer, over your own home network.

**Unofficial.** This project is not made, supported or approved by FiiO. "FiiO"
and "SR11" are used only to say which device the app works with. It does not
change the SR11's firmware.

## Status

Early development. There is no release to download yet. Today the app needs
Python 3 already on the Mac, and the music library has to be read from the SR11
with a command. The plan is for the finished app to need neither.

It has been developed against one SR11. Other firmware versions, large
libraries and other home networks are untested.

## Requirements

- A Mac with Apple silicon and macOS 14 or later
- Xcode's command line tools, which include Swift and Python 3
- A FiiO SR11 on the same network, with music on its own storage
- FiiO Control, and any other app using the SR11, closed while Tonearm connects

## Build

```bash
macos/build_app.sh
```

This runs the Mac tests and creates `macos/build/Tonearm for SR11.app`. It does
not install or open it. The app is not notarized by Apple.

Cover art also needs two Python packages:

```bash
python3 -m pip install -r requirements-artwork.txt
```

## Read your music library

Replace the address with your own SR11's address. This only reads the music
lists; it does not play or change anything.

```bash
python3 tools/catalogue_refresh.py 192.168.1.50
```

## Run the tests

None of the tests contact an SR11.

```bash
python3 -m unittest discover -s tests
```

```bash
cd macos && swift test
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
[LICENSE](LICENSE). It comes with no warranty.
