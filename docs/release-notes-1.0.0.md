# Stream SR11 1.0

Build 23 for Apple silicon Macs running macOS 14 or later.

Stream SR11 1.0 lets you browse and play the music on your FiiO SR11 from your
Mac, from the attached drive or a DLNA server. This release adds background
information about the album you are playing, makes playlists, the queue and
reconnecting more dependable, and keeps the app quick over long use.

## About This Album

The Listening Room can now show who made the album that is playing: a short
introduction, the release date, label and studio, the musicians and the crew.
The introduction comes from Wikipedia and the rest from MusicBrainz.

It is off until you choose **Turn On Album Info** in the Listening Room or turn
it on in **Settings → General**. The first lookup takes several seconds. The
date, label and introduction appear first, then the credits. The next album in
the queue is looked up in advance. Results are kept on this Mac, so an album is
normally looked up once. If the match is wrong, choose **Wrong Album…** to see
other matches.

Lookups send the album title, artist and sometimes a few song titles to
MusicBrainz, and the matching article's name to Wikidata and Wikipedia. These
services also see your internet address.

## Using the library

Scrolling through Tracks could crash the app. That is fixed.

Smaller windows give track titles more room and keep the sidebar footer
separate from navigation. Hover over a playlist for its full name and song
count. DLNA favourites group albums and tracks separately.

Shuffle and Repeat fit on smaller screens. Dragging a song onto another row
moves it to that position in both playlists and the queue. **Detach Queue**
stops the app following the queue. Audio can continue on the SR11.

## Saved playlists

New entries remember the selected recording when several tracks share a
title, artist and album. If the recording cannot be identified after a scan,
the entry stays in the playlist as **Unavailable**. Earlier versions saved
only the names. For an ambiguous older entry, remove it and add the intended
recording again.

Large playlists now prepare the queue in batches, and long lists scroll more
smoothly. Repeated songs keep their own places.

## Reconnecting and artwork

When the SR11 reconnects, the queue waits for fresh track information. It
keeps the current occurrence of a repeated song. If it cannot safely identify
the queue entry, automatic advancement pauses. Choose the song to resume.

DLNA favourites reuse covers already loaded in this session. Opening
Favourites does not request artwork from a server. A placeholder appears
when a cover is unavailable or has left the cache.

Cover searches now also try the album's general cover when the matched edition
has none of its own.

## Faster over long use

The safety log, which remembers commands sent to the SR11, used to grow with
every command. It now keeps the 300 newest finished commands. Unconfirmed
commands are always kept.

The app also reads that log and the play queue again only when they have
changed. The queue and the track lists of albums, artists and genres build only
the rows you can see.

## Tested with

One SR11, one Mac and about 6,750 tracks. DLNA was tested with MiniDLNA and
FLAC files. Other firmware versions, servers and larger libraries may behave
differently. The README lists the known limitations.

## Updating

Quit Stream SR11 before replacing the app in Applications. Your library,
playlists, favourites, history and settings stay in place.

The app is ad hoc signed and has not been notarised by Apple. Only install
builds you trust. To check the installer, put the DMG and its checksum in the
same folder and run the following command there.

```sh
shasum -a 256 -c Stream-SR11-1.0.0.dmg.sha256
```
