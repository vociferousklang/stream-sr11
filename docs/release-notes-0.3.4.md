# Stream SR11 0.3.4

Build 15 for Apple silicon Macs running macOS 14 or later.

## Waveform covers

Albums and tracks without artwork now get a colourful waveform cover.
The title and artist determine the waveform, playhead position and one of
12 colour palettes. Each design stays consistent when you reopen the app
and adapts to dark themes and Daylight.

Large covers show the title and artist. Small thumbnails show just the
waveform, including in the Tracks table, search results, favourites and
listening history. Real artwork takes priority whenever it is available.

Stream SR11 creates the designs locally from library metadata. The waveforms
are decorative and do not represent audio levels or playback progress.
Your music files stay untouched.

## Updating

Quit Stream SR11, including any preview copy, before replacing the app in
Applications. Your preferences, library and listening history stay in place.

The app is ad hoc signed and has not been notarised by Apple. Only install
builds you trust. Download the DMG and its checksum to the same directory,
then run this command there to verify the image.

```sh
shasum -a 256 -c Stream-SR11-0.3.4.dmg.sha256
```
