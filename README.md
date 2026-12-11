<img src="docs/icon.png" width="128" alt="Stream SR11's icon: a record and a tonearm">

# Stream SR11

A Mac app for browsing and playing the music stored in a FiiO SR11 network
streamer, over your own home network.

**Unofficial.** This project is not made, supported or approved by FiiO. "FiiO"
and "SR11" are used only to say which device the app works with. It does not
change the SR11's firmware.

## What it does

- Finds your SR11 on the network and reads its music library
- Browses and searches songs, albums, artists and genres
- Plays, pauses, skips and moves within a song, with a queue
- Keeps favourites and a list of what you played
- Remembers each song's length, sample rate, bit depth and DSD or PCM type once
  you have played it, and sums them up on the album page
- Looks up missing album covers when you ask it to
- Finds DLNA music servers on your network, shows their artists, albums and
  songs, and plays them on the SR11
- Has a mini player, a menu bar control and a choice of colours

It controls the SR11; the music still plays from the SR11 to your own DAC or
amplifier. It does not play through the Mac or change the volume.

## Before you try it

This is an early version. It was developed and tested with one SR11, one Mac and
a library of about 6,750 songs. Other firmware versions, bigger libraries, other
networks and older versions of macOS are untested. DLNA is new and was tested with
one server, MiniDLNA, and FLAC files.

You need:

- A Mac with Apple silicon and macOS 14 or later
- A FiiO SR11 on the same network, with its music drive plugged in, or a DLNA
  server on that network
- FiiO Control, and any other app using the SR11, closed while Stream SR11 connects,
  because the SR11 takes one app at a time

## Install

1. Download the `.dmg` file from this project's
   [Releases](https://github.com/vociferousklang/stream-sr11/releases) page
   and open it.
2. Drag **Stream SR11** onto **Applications**, then open it from there.
3. Your Mac says Apple could not check the app. Checking needs a paid Apple
   membership, which this free project does not have. Click **Done**, not
   **Move to Bin**.
4. In **System Settings > Privacy & Security**, scroll down to Security, click
   **Open Anyway** and confirm with your password.
5. If your Mac asks about devices on your local network, click **Allow**.

The same steps, and how to remove the app, are in
[Read Me First](macos/installer/Read%20Me%20First.txt) inside the download. Only
install a copy that came from this page. Nothing else has to be installed.

## Read your music library

Open the app and choose **Find My SR11**. The app listens for the SR11 on your
network; you can also type its address. Then choose **Read My Music**. This only
reads the music lists; it does not play or change anything. A few thousand songs
take several minutes. Nothing is saved until the whole list has been read, so a
scan that is cancelled or interrupted leaves your library as it was.

Then choose **Connect** to play.

After adding or removing music, choose **Library > Scan SR11 Again**. Disconnect
first: the SR11 takes one connection at a time.

If your router gives the SR11 a new address, choose **Library > Find My SR11**.
The app compares some songs to check that it is the same SR11, so no new scan is
needed. The app keeps one SR11's library at a time.

If two albums have exactly the same name, the SR11 cannot tell them apart, and
the app shows their songs together.

## Play from a DLNA server

Turn the SR11's knob to **DLNA**, open **DLNA Servers** in the sidebar and choose
a server. Play an album or a list with **Play**, or double-click a song to start
there. Right-click for **Play Next** and **Add to Queue**.

- The SR11 plays either its own drive or DLNA, depending on the knob. Turn it back
  to LOCAL for your library.
- The queue is kept in the app, so leave the app open and the Mac awake. When you
  quit, the SR11 ends with the song that plays or the one after it.
- If you choose another song while paused, the old one plays for a second or two
  first. The SR11 only takes a new song while it plays or is fully stopped.
- There is a short pause between songs, so albums that run on without a break are
  interrupted.
- The mini player, favourites and history are only for the SR11's own drive.

## If something goes wrong

Please [open an issue](https://github.com/vociferousklang/stream-sr11/issues)
and say what you did, what you expected, what happened, your macOS version and
your SR11's firmware version. Issues are public, so do not attach your library
or safety log.

If songs never start, check that your DAC or amplifier is switched on and not in
standby. The SR11 may choose a song but leave it paused until then.

If the app says a command is uncertain, the SR11 may or may not have acted on it.
Check what it is playing before trying again.

## Build it yourself

You need Xcode, opened once so that it can finish setting itself up.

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

This runs the Mac tests and creates `macos/build/Stream SR11.app`. It does
not install or open it. The app is not notarized by Apple.

To make the disk image that people download, in `dist`:

```bash
macos/make_installer.sh
```

## Run the tests

None of the tests contact an SR11.

```bash
macos/vendor/python/bin/python3 -B -m unittest discover -s tests
```

```bash
cd macos && swift test
```

To try the DLNA page without a server, start a pretend one, together with a
silent pretend SR11 in DLNA mode. Only this Mac can reach them:

```bash
macos/vendor/python/bin/python3 -B -m tests.fake_dlna
```

To try scanning without an SR11, start a pretend one with an invented library
and choose `127.0.0.1` in the app. It is announced on this Mac only:

```bash
macos/vendor/python/bin/python3 -B -m tests.fake_sr11 --songs 3000 --delay 0.02
```

## Your data and privacy

- The library, favourites, history and safety log stay on your Mac, in
  `~/Library/Application Support/Stream SR11`.
- The app talks to the SR11 directly on your network. It has no accounts,
  analytics or tracking.
- When you open **DLNA Servers**, the app asks your network which music servers
  are there, then reads lists and covers from the one you choose. It does not
  change anything on the server or save what it reads. When you play a song, the
  app gives its address to the SR11, which fetches it from the server itself.
- Looking up cover art happens only when you ask for it. It sends artist, album
  and sometimes track names to MusicBrainz, and fetches covers from the Cover Art
  Archive. Like any website, they also see your internet address.
- The safety log records commands that were sent to the SR11 but not confirmed,
  so that the app never repeats one blindly. Do not delete it.

## Licence

Copyright © 2026 Vociferous Klang. Free software under the GNU General Public
License, version 3 or (at your option) any later version. See
[LICENSE](LICENSE). It comes with no warranty. Other people's software included in
the app is listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
