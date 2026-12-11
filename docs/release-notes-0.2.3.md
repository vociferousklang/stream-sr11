# Stream SR11 0.2.3

This release fixes the colour schemes. Choosing one in Settings > Appearance
used to change only the Listening Room, the mini player and parts of the menu
bar panel. It now changes the whole app at once: the sidebar, title bar, library
pages, playback bar and Settings.

Two things will look different:

- With Album Art, the scheme a new copy starts with, the whole app now takes its
  colour from the cover that is playing.
- The separate Mode setting (Automatic, Dark, Light) has gone, because the scheme
  now decides. Daylight is light; the other four are dark. If you used the
  light mode, choose Daylight.

A few parts drawn by macOS, such as the bar on a selected song, keep your Mac's
own highlight colour. Playback, your library and DLNA work as they did in 0.2.2.

**Updating:** quit Stream SR11, open `Stream-SR11-0.2.3.dmg` and drag the app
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
