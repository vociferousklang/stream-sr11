# Stream SR11 0.2.4

This release fixes the orange Detached notice, which never appeared. When the
queue is playing and the SR11 moves on to a song outside it (for example after
you change song in the FiiO app, or when a shuffled queue's song ends and the
SR11 carries on in its own order), the Listening Room, mini player and menu bar
now say so and offer Play Queue to start the queue again. The notice
stays hidden when you left the queue yourself (by choosing another song, pausing
the queue or removing the playing song) and when the queue has finished.

It also improves the notices for the other people's software that the app
includes. `THIRD_PARTY_NOTICES.md` now links to the exact source of each part
(Python, its build, Pillow and its image libraries, and Mutagen) and says how to
get it if a link stops working. It also adds the FreeType Team credit in the
form FreeType's licence asks for, and a notice for the HACL* code built into
Python. The notices are also included inside the app.

Nothing else has changed for you. Playback, your library, DLNA and the colour
schemes otherwise work as they did in 0.2.3.

**Updating:** quit Stream SR11, open `Stream-SR11-0.2.4.dmg` and drag the app
onto Applications, replacing the old one. Your library, favourites and history
are kept. Your Mac will warn again that Apple has not checked the app; "Read Me
First" shows how to open it anyway. If you are updating from 0.2.0 or
earlier and the old icon still shows afterwards, restart your Mac.

**New here?** You need a Mac with Apple silicon and macOS 14 or later, and a
FiiO SR11 on the same network. What the app does and its known limits are in the
[0.1.0 notes](https://github.com/vociferousklang/stream-sr11/releases/tag/v0.1.0)
and, for playing from a DLNA server, the
[0.2.0 notes](https://github.com/vociferousklang/stream-sr11/releases/tag/v0.2.0).

To check the download, compare its SHA-256 fingerprint with the `.sha256` file
next to it.

Not made, supported or approved by FiiO. Free software under the GNU General
Public License, version 3 or later, with no warranty.
