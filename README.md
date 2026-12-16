<p align="center">
  <img src="docs/spectrum.svg" width="128" alt="Stream SR11 audio spectrum logo">
</p>

<h1 align="center">Stream SR11</h1>

<p align="center"><strong>Digital music. Direct control.</strong></p>
<p align="center">Your music. Your hi-fi. Controlled from your Mac.</p>

<p align="center">
  <a href="https://github.com/vociferousklang/stream-sr11/releases/latest"><img src="https://img.shields.io/github/v/release/vociferousklang/stream-sr11?label=Release&amp;color=526b82" alt="Latest release"></a>
  <img src="https://img.shields.io/badge/macOS-14%2B-526b82" alt="macOS 14 or later">
  <img src="https://img.shields.io/badge/Architecture-Apple%20silicon-526b82" alt="Apple silicon">
  <a href="LICENSE"><img src="https://img.shields.io/badge/Licence-GPL--3.0--or--later-39776b" alt="GPL-3.0 or later"></a>
</p>
<p align="center">
  <strong><a href="https://github.com/vociferousklang/stream-sr11/releases/latest">Download for macOS</a></strong> &nbsp;·&nbsp;
  <a href="https://vociferousklang.github.io/stream-sr11/">Project website</a> &nbsp;·&nbsp;
  <a href="#installation">Installation</a> &nbsp;·&nbsp;
  <a href="https://vociferousklang.github.io/stream-sr11/#faq">FAQ</a> &nbsp;·&nbsp;
  <a href="https://github.com/vociferousklang/stream-sr11/issues">Support</a>
</p>

![Stream SR11 Listening Room with album artwork, playback controls and upcoming tracks](docs/screenshots/listening-room.webp)

## Overview

Stream SR11 is a free, open-source macOS controller for the **FiiO SR11**. Browse albums on a USB drive or a DLNA music server, choose a track and organise your queue from your Mac.

**Your SR11 plays the music.** It reads from the attached drive or streams directly from your server to your hi-fi. Stream SR11 leaves your music files and device firmware untouched.

Developed independently of FiiO. See [Independence and trademarks](#independence-and-trademarks).

## Features

### Two ways to listen

- **Local USB** — Connect a drive to the SR11 and scan it once. Browse by cover, artist, track or genre. Press **⌘K** to search across your local library. You can browse the saved catalogue even when the SR11 is offline.
- **DLNA** — Choose a compatible music server on your NAS or computer. Play an album or add tracks to the queue. Keep Stream SR11 open and your Mac awake so the queue can advance.

| Feature | Local USB | DLNA |
| --- | :---: | :---: |
| Browse albums and artists | Yes | Yes |
| Album artwork | Yes | Yes |
| Playback controls | Yes | Yes |
| Listening queue | Yes | Yes |
| Unified library search | Yes | No |
| Favourites | Yes | Yes |
| Listening history | Yes | No |
| Mini player and menu bar | Yes | Yes |
| Saved playlists | Yes | No |
| Offline library browsing | Yes | No |

DLNA has been tested with MiniDLNA and FLAC files on one SR11. See [known limitations](#known-limitations) for compatibility and playback details.

### Inside the local library

- **Listening Room** — Choose from five themes, including Album Art, which adapts to the current cover. Control playback from the floating mini player or the macOS menu bar.
- **Queue** — Play, pause, skip or seek. Drag tracks to change their order, save favourites and revisit recently played music.
- **Playlists** — Save albums and songs to playlists on this Mac. Rename them, drag songs into order and play a playlist through the queue. Playlists keep their songs after a new scan.
- **Audio information** — See duration, sample rate, bit depth and PCM or DSD format as the SR11 reports them. Album summaries describe the source files. The app doesn’t measure the digital output.
- **Artwork** — Look up missing covers on demand through MusicBrainz and the Cover Art Archive. See [privacy and local data](#privacy-and-local-data).
- **About This Album** — Read who made the album that is playing, when it came out and its background in the Listening Room. Off until you turn it on.

## Screenshots

<table>
<tr>
<td width="50%"><img src="docs/screenshots/albums.webp" alt="Artwork-led album library with sorting and genre filters"><br><strong>Album library</strong></td>
<td width="50%"><img src="docs/screenshots/album.webp" alt="Album details and device-reported audio information"><br><strong>Audio information</strong></td>
</tr>
<tr>
<td><img src="docs/screenshots/queue.webp" alt="Playback queue with current track highlighted"><br><strong>Playback queue</strong></td>
<td><img src="docs/screenshots/mini-album-art.webp" width="240" alt="Compact mini player with album artwork and controls"><br><strong>Mini player</strong></td>
</tr>
</table>

These screenshots show the local library in an earlier build, before DLNA support. The artists, albums and artwork are fictional.

[Try all five themes on the website](https://vociferousklang.github.io/stream-sr11/#themes)

## System requirements

| Component | Requirement |
| --- | --- |
| Mac | Apple silicon |
| macOS | 14 (Sonoma) or later |
| Network | Mac and FiiO SR11 on the same local network |
| Music source | Music drive attached to the SR11 (LOCAL mode), or a DLNA music server on the same network (DLNA mode). |
| Connection | Close FiiO Control and any other app using the SR11 before connecting; the device accepts one app connection at a time. |

> [!NOTE]
> Stream SR11 has been tested with one SR11, one Mac and approximately 6,750 tracks. Other firmware versions, larger libraries, different networks and older macOS versions remain untested. DLNA support was tested with one SR11, MiniDLNA and FLAC files; other servers and formats are not yet verified.

## Installation

1. **Download and install.** Download the DMG and its checksum from [GitHub Releases](https://github.com/vociferousklang/stream-sr11/releases/latest). [Verify your download](#verify-your-download), open the disk image, drag **Stream SR11** into Applications and launch it from there.
2. **Approve the app in macOS.** Apple hasn’t notarised Stream SR11. If macOS says Apple couldn’t check the app, choose **Done**. Only if you trust the verified download, go to **System Settings → Privacy & Security**, choose **Open Anyway** and confirm if prompted.
3. **Connect your SR11.** Allow local network access when prompted, then follow the [setup instructions for your music source](#getting-started).

**Updating to 1.0?** Quit Stream SR11 before replacing it in Applications. Your preferences, library and history stay in place. No catalogue conversion is needed. From 0.4.0 on, the app tells you when a newer version is published.

Only install copies from this project’s GitHub releases. The app includes its runtime, so you don’t need to install Python separately. See [Read Me First](macos/installer/Read%20Me%20First.txt) for installation and removal instructions.

### Verify your download

Each release provides a SHA-256 checksum alongside the installer. Download both files to the same directory, then run the following in Terminal from that directory (example for v1.0.0):

```bash
shasum -a 256 -c Stream-SR11-1.0.0.dmg.sha256
```

An OK result indicates that the file matches the published checksum. A checksum is not a substitute for Apple notarisation or independent publisher authentication.

## Getting started

### Music on the SR11's attached drive

Turn the SR11's knob to **LOCAL**.

1. Open Stream SR11 and choose **Find My SR11**, or enter the device's local address.
2. Choose **Read My Music** to index the music library. A few thousand tracks can take several minutes.
3. Choose **Connect** to enable playback control.

Library discovery and scanning are read-only with respect to the device. A replacement catalogue is saved only after a complete scan; cancellation or interruption leaves the existing library intact.

After adding or removing music, disconnect and choose **Library → Scan SR11 Again**. If the router assigns the device a new address, use **Library → Find My SR11**. The app compares sample tracks to identify the same device, so a full scan is not normally necessary.

### Music from a DLNA server

1. Turn the SR11's knob to **DLNA**.
2. Open **DLNA Servers** in the sidebar and select a server.
3. Select an album or list and choose **Play**, or double-click a track to begin there. Right-click for **Play Next** and **Add to Queue**.

Keep Stream SR11 open and your Mac awake so the DLNA queue can advance. Return the device to **LOCAL** to play music from its attached drive.

## Known limitations

### Local library

- One SR11 library is retained at a time.
- Albums with identical names are grouped together because the SR11 does not distinguish them.
- If the connection drops or a library request times out during a scan, Stream SR11 reconnects once and restarts the scan from the beginning. You can cancel while it reconnects. Your saved library stays in place until a complete scan succeeds.
- Cover artwork lookups may be slow when the metadata provider is busy.
- Audio is not played through the Mac; the application does not control volume.
- A playlist plays through the play queue. When a song ends by itself, the SR11 may continue in its own song order; the queue then shows Detached. Saved playlists hold songs from the SR11's drive only, not DLNA songs.

### DLNA

- Tested with MiniDLNA and FLAC files on one SR11. Compatibility with other servers, devices and formats is not established.
- Keep the app open and the Mac awake for queue advancement. After quitting, playback ends with the current or following track.
- Track changes while paused may briefly resume the previous track before switching; the SR11 accepts a new track while playing or fully stopped.
- There is a short pause between tracks; gapless playback is not supported.
- Listening history is limited to local-library playback.
- DLNA favourites are kept by the server's own song and album IDs, with their names as a fallback. If the server rebuilds its index, open the album again and heart the song again. DLNA favourites show covers already cached in this session and use placeholders otherwise.
- If the SR11 stops responding, power-cycle the device.

## What’s new

**v1.0.0 (Build 23)** adds About This Album, fixes a crash when scrolling Tracks, improves playlist matching, queue preparation and recovery after a disconnect, and does less work in the background. [Read the release notes](docs/release-notes-1.0.0.md).

Earlier releases introduced saved playlists, waveform covers, DLNA discovery and playback, expanded appearance themes and refined queue status presentation. Browse the [complete changelog](CHANGELOG.md) or [release history](https://github.com/vociferousklang/stream-sr11/releases).

## Privacy and local data

- The library, favourites, playlists, listening history and playback safety log are stored under `~/Library/Application Support/Stream SR11`.
- The application communicates directly with the SR11 on your local network. It has no accounts, analytics or tracking.
- In DLNA mode the application discovers servers and reads lists and covers from the selected server without modifying it or saving what it reads. The SR11 fetches the selected music directly from the server; the Mac sends the track address.
- MusicBrainz artwork retrieval is initiated only on request. Artist, album and sometimes track names are sent to MusicBrainz, with images retrieved from the Cover Art Archive. These services also receive your internet address.
- About This Album is off until you turn it on in the Listening Room or in **Settings → General**. While it is on and the Listening Room is open, the app looks up the album you are playing and, in advance, the next album in the queue: it sends the album title, artist and sometimes a few song titles to MusicBrainz, and the matching article's identifier and title to Wikidata and Wikipedia. These services also receive your internet address. Results are saved on this Mac, so an album is normally looked up once.
- Update check: when the app opens, it asks GitHub for the newest published version (turn this off in **Settings → Updates**; **Check for Updates…** is also in the app menu). The request names the app and its version, and GitHub sees your internet address. If there is a newer version, the app offers to open its download page. Nothing is downloaded or installed automatically, and the library, favourites, history, covers and settings are not changed.
- The safety log records commands that were sent but not confirmed, preventing blind replay of uncertain commands. Do not delete it.
- The application does not modify the device firmware or files on the attached music drive.

For security-related reports, see [SECURITY.md](SECURITY.md).

## Technical architecture

```mermaid
flowchart TD
    UI["macOS · Swift / SwiftUI"] <-->|"Loopback HTTP / JSON + events"| Backend["Python control backend"]
    Backend <-->|"Read and update local data"| Cache["SQLite catalogue and local user state"]
    Backend <-->|"Local search queries"| Search["Rust search helper · Python fallback"]
    Backend <-->|"Local network · discovery and control"| SR11["FiiO SR11"]
    Drive["Attached music drive"] --> SR11
    Backend <-->|"Discovery and browsing"| Server["DLNA music server"]
    Server -->|"Media stream in DLNA mode"| SR11
    SR11 -->|"Digital audio"| HiFi["DAC / amplifier"]
```

The SwiftUI application provides the user interface; a bundled Python helper handles discovery, catalogue management and playback control. The helper exposes an authenticated loopback-only API to the Mac interface. The local device catalogue is stored in SQLite, separately from user-owned state. A bundled Rust helper ranks local library search results; if it becomes unavailable, the Python backend handles search for the remainder of that library session. In DLNA mode the helper browses network music servers and manages the queue while the SR11 retrieves the audio directly.

See [Architecture](docs/architecture.md) for component responsibilities and the playback safety model.

## Building from source

Use an Apple silicon Mac with Xcode installed and opened at least once. The default build also needs Rust and Cargo with the `aarch64-apple-darwin` target and the `rust-docs` component, which rustup installs by default and which supplies the Rust licence notice bundled with the app. When you change Rust version, update the Rust row in `THIRD_PARTY_NOTICES.md`; the build stops if they differ. From the repository root, fetch the bundled Python runtime, XML parser and artwork dependencies (approximately 29 MB). The script verifies pinned SHA-256 fingerprints and keeps its installation inside the project.

```bash
macos/fetch_python.sh
macos/build_app.sh
```

The build script runs the Swift tests and creates `macos/build/Stream SR11.app`. It does not install or open the application. The resulting app is not notarised.

Global library search uses a local Rust helper. The build checks its architecture, signs it and runs a sample search before replacing the previous build. If the helper fails during use, Python handles the query and subsequent searches for that library session. Users of the built app need no Rust installation.

To build with Python search only, run `STREAMSR11_RUST_SEARCH=0 bash macos/build_app.sh`. Both builds use the same catalogue. The standalone development backend still defaults to Python.

If you extracted the source archive, initialise a local Git index in its folder with `git init` and `git add .` before preparing the release. No remote or commit is needed. The release checks use the index to identify source files.

To prepare the installer and matching source archive from a clean Git checkout on Apple Silicon, run `bash Prepare-1.0.0.command`. This runs tests and verifies the mounted disk image before exporting it under `dist`.

## Development and testing

For a standalone Python environment, run `python3 -m pip install -r requirements.txt` inside a virtual environment. The macOS build installs these dependencies automatically when you run `macos/fetch_python.sh`.

The repository includes Python and Swift unit tests and a simulated SR11. Tests do not contact real SR11 hardware.

From the repository root, after fetching the runtime:

```bash
macos/vendor/python/bin/python3 -B -m unittest discover -s tests
(cd macos && swift test)
```

For local discovery and catalogue testing with a fictional music library:

```bash
macos/vendor/python/bin/python3 -B -m tests.fake_sr11 --songs 3000 --delay 0.02
```

Choose `127.0.0.1` in the app. The simulated device is announced on the local Mac only.

For DLNA testing without physical hardware, run the local simulated music server and silent renderer:

```bash
macos/vendor/python/bin/python3 -B -m tests.fake_dlna
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for development and fixture guidance.

## Support and contributing

For playback that does not start, first check that your DAC or amplifier is powered on and not in standby. If the app reports an uncertain command, check the SR11's actual playback state before retrying.

To report a reproducible problem or suggest an improvement, [open an issue](https://github.com/vociferousklang/stream-sr11/issues). Include the application, macOS and SR11 firmware versions, expected and actual behaviour, and steps to reproduce. For DLNA issues, include the server software and audio format.

Issues are public. Do not attach a real music library, safety log, packet capture or private network information. See [contribution guidance](CONTRIBUTING.md) before opening a pull request.

## Licence and acknowledgements

Copyright © 2026 Vociferous Klang. Stream SR11 is free software under the [GNU General Public License, version 3 or later](LICENSE), without warranty.

Bundled third-party components are documented in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). MusicBrainz and the Cover Art Archive provide optional artwork metadata and images. MusicBrainz also provides album facts and credits, and Wikipedia album introductions under [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/).

## Independence and trademarks

Stream SR11 is an independent, unofficial application developed to provide interoperability with the FiiO SR11 network audio transport.

Stream SR11 is not affiliated with, endorsed by or sponsored by FiiO. FiiO and its associated product names are trademarks of their respective owners and are referenced solely to identify compatible hardware.
