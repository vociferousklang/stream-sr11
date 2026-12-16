# Changelog

## 1.0.0 — 2026-12-16

- Improve compact layouts, playlist navigation and DLNA favourites. Align drag and drop, queue controls, connection prompts and playback status across views.
- Distinguish recordings in saved playlists and keep ambiguous entries unavailable.
- Batch queue preparation, refresh rapid edits and reduce work while scrolling.
- Keep the current repeat on reconnect and pause if a safe match is unavailable.
- Share DLNA artwork requests and reuse cached covers in Favourites.
- Fix a crash while scrolling Tracks, where a song row could lose the app's shared state. Builds also keep private crash symbols on the builder's Mac.
- Add About This Album to the Listening Room: an introduction from Wikipedia, and the release date, label, studio, musicians and crew from MusicBrainz. The date, label and introduction appear first while the credits load, and the next album in the queue is looked up in advance. Lookups are off until you turn them on, and results are kept on this Mac.
- Limit the safety log to the 300 newest finished commands, so commands stay quick over months of use. Unconfirmed commands are always kept. Read the log again only after it has changed.
- Send the play queue to the app only when it has changed, and build only the visible rows in the queue, album, artist and genre track lists.
- Try the album-level cover when the matched edition has none.
- Remove code the app no longer uses.

See the [release notes](docs/release-notes-1.0.0.md).

## 0.4.0 — 2026-12-13

- Heart songs and albums on DLNA servers. They appear under From DLNA Servers in Favourites and play from there. Favourites for the SR11's drive are unchanged.
- Show DLNA playback in the mini player and the menu bar, with controls, seeking and a heart for the current song.
- Add saved playlists. Create, rename and delete them from the sidebar's Playlists section, add albums and songs from their right-click menus, drag songs into order and play a playlist through the queue. They are kept on this Mac and keep their songs after a new scan.
- Remove the switched-off Rust connection, decoder, playback and DLNA experiments and their build options. The Rust search helper and its Python fallback are unchanged.
- Check GitHub for a newer version when the app opens (can be turned off) and from **Check for Updates…** in the app menu and **Settings → Updates**. A newer version opens its download page; nothing is downloaded or installed automatically, and no library data or settings are changed.
See the [release notes](docs/release-notes-0.4.0.md).

## 0.3.4 — 2026-12-13

- Show waveform covers in 12 colour palettes when album or track artwork is missing. The title and artist determine the design.
- Add compact thumbnails to the Tracks table, search results, favourites and listening history.
- Keep real cover art in preference to generated artwork.

See the [release notes](docs/release-notes-0.3.4.md).

## 0.3.3 — 2026-12-13

- Restart a library scan once after a dropped connection or read timeout. Allow cancellation while reconnecting.
- Wait for fresh track information after reconnecting before updating the queue. Exclude time offline when checking whether the final song has finished.
- Ignore late playback, queue and storage responses from a previous connection in the Mac app.

See the [release notes](docs/release-notes-0.3.3.md).

## 0.3.2 — 2026-12-13

- Record search fallback reasons while keeping search terms out of logs.
- Include the Rust standard library notice and check the toolchain version during packaging.
- Read version information from the backend and Info.plist.
- Fix the macOS connection test and add a macOS test script.

See the [release notes](docs/release-notes-0.3.2.md).

## 0.3.1 — 2026-12-13

- Applied the Glass setting across the library, queue, sidebar, playback bars, Listening Room and mini player in all five themes.
- Updated the theme previews in Settings and labelled the selected scheme.
- Kept solid backgrounds when macOS Reduce Transparency is enabled.

See the [release notes](docs/release-notes-0.3.1.md).

## 0.3.0

- Local API responses use configured origins, device discovery listens for group announcements, and DLNA uses defusedxml to reject document types and entity declarations.
- Global library search uses a local Rust helper with automatic Python fallback.
- Search stores fewer intermediate matches and releases cached catalogue data on close.
- Reopening a library after a refresh now shows the current albums and tracks together.
- Connection handling ignores late activity and disconnect reports from older sessions.

See the [release notes](docs/release-notes-0.3.0.md).

## 0.2.4 — 2026-12-11

- Fixed the orange Detached notice never appearing in the Listening Room, mini player and menu bar. When the SR11 moves on to a track outside the queue, they now say so and offer Play Queue. The notice stays hidden when you left the queue yourself (picked another track, paused the queue or removed the playing track) or when the queue has finished.
- Third-party notices now give the exact source of each bundled part (Python, its build, Pillow and its image libraries, Mutagen) and say how to get it if a link stops working.
- Added the FreeType Team credit in the form FreeType's licence asks for, and a notice for the HACL* code built into Python.
- No other changes to playback, the library, DLNA or the look of the app.

See the [0.2.4 release notes](https://github.com/vociferousklang/stream-sr11/releases/tag/v0.2.4) for update instructions.

## 0.2.3 — 2026-12-11

- Fixed colour schemes applying only to the Listening Room and mini player. Choosing a scheme now changes the whole app at once: sidebar, title bar, library pages, playback bar, sheets and Settings.
- Removed the separate Mode setting (Automatic, Dark, Light). The scheme now decides: Daylight is light and the others are dark.
- No changes to playback, the library or DLNA.

See the [0.2.3 release notes](https://github.com/vociferousklang/stream-sr11/releases/tag/v0.2.3) for update instructions.

## 0.2.2 — 2026-12-11

- Added credits for FreeType, the Independent JPEG Group, MusicBrainz and the Cover Art Archive.
- The project's web address is now part of the standard identification sent with every artwork lookup. The app already sent it.
- No changes to playback, the library or DLNA.

See the [0.2.2 release notes](https://github.com/vociferousklang/stream-sr11/releases/tag/v0.2.2) for update instructions.

## 0.2.1 — 2026-12-11

- Replaced the app icon with the seven-bar spectrum mark used on the project page and website.
- No changes to playback, the library or DLNA.

See the [0.2.1 release notes](https://github.com/vociferousklang/stream-sr11/releases/tag/v0.2.1) for update instructions.

## 0.2.0 — 2026-12-11

- Added DLNA music-server discovery and browsing of artists, albums, tracks and artwork.
- Added direct playback on the SR11 from a selected server, with pause, skip, seek and an application-managed queue.
- Initial DLNA compatibility testing used MiniDLNA and FLAC files. Gapless transitions and DLNA mini player, favourites and history are not supported in this release.

See the [0.2.0 release notes](https://github.com/vociferousklang/stream-sr11/releases/tag/v0.2.0) for setup, updating and known limitations.

## 0.1.1 — 2026-12-11

- Fixed the sidebar being hidden before the initial music library scan.
- Existing libraries, favourites and history are preserved when updating.

See the [0.1.1 release notes](https://github.com/vociferousklang/stream-sr11/releases/tag/v0.1.1) for update instructions.

## 0.1.0 — 2026-12-11

First public release.

- Native macOS music library browser and playback controller for the FiiO SR11.
- Local network discovery, library indexing, search and browsing by album, artist, track and genre.
- Playback and queue controls, favourites and listening history.
- Device-reported track and album audio information.
- Optional cover artwork lookup, five appearance themes, mini player and menu bar controls.

See the [0.1.0 release notes](https://github.com/vociferousklang/stream-sr11/releases/tag/v0.1.0) for requirements, installation details and known limitations.

