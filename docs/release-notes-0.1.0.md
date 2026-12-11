# Stream SR11 0.1.0

The first public version of an unofficial Mac app for browsing and playing the
music on a FiiO SR11.

- Finds your SR11 on the network and reads its music library
- Plays, pauses, skips and moves within a song, with a queue
- Searches songs, albums, artists and genres, and keeps favourites and history
- Learns each song's technical details while it plays and shows a summary for
  each album
- Looks up missing covers when you ask, using MusicBrainz and the Cover Art Archive

**You need** a Mac with Apple silicon and macOS 14 or later, and an SR11 on the
same network.

**Installing:** open `Stream-SR11-0.1.0.dmg` and follow "Read Me First".
Your Mac will warn that Apple has not checked the app, because this free project
does not pay for Apple's membership. The guide shows how to open it anyway.

**This is an early version.** It has been tested with one SR11, one Mac and about
6,750 songs. Close FiiO Control, on your phone too, before connecting.

**Known limits**

- It keeps one SR11's library at a time.
- Albums with exactly the same name are shown together.
- A scan stops if the SR11 does not answer one request in time. Your existing
  library is kept; scan again.
- Cover searches can be slow when MusicBrainz is busy.

To check the download, compare its SHA-256 fingerprint with the `.sha256` file
next to it.

Not made, supported or approved by FiiO. Free software under the GNU General
Public License, version 3 or later, with no warranty.
