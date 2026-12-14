# Stream SR11 0.4.1

Build 17 for Apple silicon Macs running macOS 14 or later.

## Saved playlists

New entries remember the selected recording when several tracks share a
title, artist and album. If the recording cannot be identified after a scan,
the entry stays in the playlist as **Unavailable**. Earlier versions saved
only the names. For an ambiguous older entry, remove it and add the intended
recording again.

Large playlists now prepare the queue in batches. Each track still needs a
verified position in All Songs. Repeated songs retain their own places.
Rapid edits refresh the playlist, and scrolling avoids looking up the
position of every visible song from the beginning of the list.

## Reconnecting and artwork

When the SR11 reconnects, the queue waits for fresh track information. It
keeps the current occurrence of a repeated song. If it cannot safely identify
the queue entry, automatic advancement pauses. Choose the song to resume.

DLNA favourites reuse covers already loaded in this session. Opening
Favourites does not request artwork from a server. A placeholder appears
when a cover is unavailable or has left the cache.

## Updating

Quit Stream SR11 before replacing the app in Applications. The app is ad hoc
signed and has not been notarised by Apple. To check the installer, put the
DMG and checksum in the same folder and run the following command there.

```sh
shasum -a 256 -c Stream-SR11-0.4.1.dmg.sha256
```
