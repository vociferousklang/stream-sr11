# Stream SR11 0.2.0

Stream SR11 can now play music from a DLNA server on your home network, such as a
NAS or another computer.

- **New:** DLNA Servers in the sidebar finds the servers on your network and shows
  their artists, albums, songs and covers.
- **New:** play an album or a song from a server on the SR11, with pause, skip,
  moving within a song and a queue.

**To use it:** turn the SR11's knob to DLNA, open DLNA Servers and choose your
server. Turn the knob back to LOCAL for the music on the SR11's own drive.

**DLNA is new.** It has been tested with one SR11 and one server, MiniDLNA, with
FLAC files. If yours does not work, please
[report it](https://github.com/vociferousklang/stream-sr11/issues) with the name
of your server and what happened. Reports are public.

**Known limits with DLNA**

- Keep the app open and the Mac awake: the app keeps the queue.
- There is a pause of a second or two between songs.
- If you choose another song while paused, the old one plays for a second or two
  first.
- The mini player, favourites and history are only for the SR11's own drive.
- If the SR11 stops answering, switch it off and on again.

**Updating:** quit Stream SR11, open `Stream-SR11-0.2.0.dmg` and drag the app
onto Applications, replacing the old one. Your library, favourites and history
are kept. Your Mac will warn again that Apple has not checked the app; "Read Me
First" shows how to open it anyway.

**New here?** You need a Mac with Apple silicon and macOS 14 or later, and a
FiiO SR11 on the same network. What else the app does and its other known limits
are in the
[0.1.0 notes](https://github.com/vociferousklang/stream-sr11/releases/tag/v0.1.0).

To check the download, compare its SHA-256 fingerprint with the `.sha256` file
next to it.

Not made, supported or approved by FiiO. Free software under the GNU General
Public License, version 3 or later, with no warranty.
