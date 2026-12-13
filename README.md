<p align="center">
  <img src="docs/spectrum.svg" width="128" alt="Stream SR11 audio spectrum logo">
</p>

<h1 align="center">Stream SR11</h1>

<p align="center"><strong>Digital music. Direct control.</strong></p>
<p align="center">An independent native macOS controller for the FiiO SR11 network streamer.</p>

<p align="center">
  <a href="https://github.com/vociferousklang/stream-sr11/releases/latest"><img src="https://img.shields.io/github/v/release/vociferousklang/stream-sr11?label=Release&amp;color=526b82" alt="Latest release"></a>
  <img src="https://img.shields.io/badge/macOS-14%2B-526b82" alt="macOS 14 or later">
  <img src="https://img.shields.io/badge/Architecture-Apple%20silicon-526b82" alt="Apple silicon">
  <a href="LICENSE"><img src="https://img.shields.io/badge/Licence-GPL--3.0--or--later-39776b" alt="GPL-3.0 or later"></a>
</p>
<p align="center">
  <strong><a href="https://github.com/vociferousklang/stream-sr11/releases/latest">Download for macOS</a></strong> &nbsp;·&nbsp;
  <a href="https://vociferousklang.github.io/stream-sr11/">Project website &amp; demo</a> &nbsp;·&nbsp;
  <a href="#installation">Installation</a> &nbsp;·&nbsp;
  <a href="https://github.com/vociferousklang/stream-sr11/issues">Support</a>
</p>

![Stream SR11 Listening Room with album artwork, playback controls and upcoming tracks](docs/screenshots/listening-room.webp)

## Overview

Explore music stored on your FiiO SR11's attached drive or on a DLNA music server, manage playback and access audio information through a dedicated macOS interface. Stream SR11 communicates directly with the device over your local network.

**The SR11 remains the playback device.** Audio is delivered to your existing DAC or amplifier, not played through your Mac. No firmware modification or changes to the music files are required.

Stream SR11 is free, open-source software developed independently of FiiO. See [Independence and trademarks](#independence-and-trademarks).

## Features

| Area | Capabilities |
| --- | --- |
| **Music library** | Automatic device discovery, local library cache, artwork-led album browsing, artist and genre views, sorting, filtering and integrated search (Command-K). Browse the cached library even when the SR11 is offline. |
| **Local playback** | Play, pause, skip, seek, build and reorder a queue, save favourites and revisit listening history. |
| **Network music (DLNA)** | Discover music servers, browse artists, albums, tracks and covers, and play music directly from the server on the SR11 with playback controls and an application-managed queue. |
| **Audio information (local library)** | Track duration, sample rate, bit depth and PCM/DSD format, with album-level summaries. Information accumulates from device-reported data during playback. |
| **macOS experience** | Dedicated Listening Room, five appearance themes including adaptive Album Art, floating mini player and menu bar controls for local playback. |
| **Artwork** | Optional on-demand retrieval of missing covers through MusicBrainz and the Cover Art Archive. |
| **Privacy** | Local library storage, no accounts, analytics or tracking. |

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

Screenshots show the local-library interface using a demonstration library with fictional artists, albums and artwork; they predate the DLNA interface. See the [project website](https://vociferousklang.github.io/stream-sr11/#video) for a video walkthrough and interactive theme previews.

## System requirements

| Component | Requirement |
| --- | --- |
| Mac | Apple silicon |
| macOS | 14 (Sonoma) or later |
| Network | Mac and FiiO SR11 on the same local network |
| Music source | Music drive attached to the SR11 (LOCAL mode), or a DLNA music server on the same network (DLNA mode). |
| Connection | Close FiiO Control and any other app using the SR11 before connecting; the device accepts one app connection at a time. |

> [!NOTE]
> This is an early public release, tested with one SR11, one Mac and approximately 6,750 tracks. Other firmware versions, larger libraries, different networks and older macOS versions remain untested. DLNA support was tested with one SR11, MiniDLNA and FLAC files; other servers and formats are not yet verified.

## Installation

1. Download the DMG from [GitHub Releases](https://github.com/vociferousklang/stream-sr11/releases/latest).
2. Open the disk image, drag **Stream SR11** into Applications and launch it.
3. Stream SR11 is not currently notarised by Apple. If macOS reports that Apple could not check the app, choose **Done**, not **Move to Bin**.
4. In **System Settings → Privacy & Security**, scroll to Security, choose **Open Anyway** and confirm with your password if prompted.
5. If asked, allow local network access.

Only install copies from this project's GitHub releases. The application includes its required runtime; no separate Python installation is needed. See [Read Me First](macos/installer/Read%20Me%20First.txt) for the installation and removal guide included in the DMG.

### Verify your download

Each release provides a SHA-256 checksum alongside the installer. Download both files to the same directory, then run the following in Terminal from that directory (example for v0.2.4):

```bash
shasum -a 256 -c Stream-SR11-0.2.4.dmg.sha256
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

Keep Stream SR11 open and the Mac awake while listening: the application maintains the DLNA queue. Return the device to **LOCAL** to play music from its attached drive.

## Known limitations

### Local library

- One SR11 library is retained at a time.
- Albums with identical names are grouped together because the SR11 does not distinguish them.
- A scan stops if the device fails to respond to a request in time. Your existing library is retained; retry the scan.
- Cover artwork lookups may be slow when the metadata provider is busy.
- Audio is not played through the Mac; the application does not control volume.

### DLNA

- Tested with MiniDLNA and FLAC files on one SR11. Compatibility with other servers, devices and formats is not established.
- Keep the app open and the Mac awake for queue advancement. After quitting, playback ends with the current or following track.
- Track changes while paused may briefly resume the previous track before switching; the SR11 accepts a new track while playing or fully stopped.
- There is a short pause between tracks; gapless playback is not supported.
- The mini player, favourites and listening history are currently limited to local-library playback.
- If the SR11 stops responding, power-cycle the device.

## Release history

**0.3.0** speeds up library search and fixes stale results after a catalogue refresh. See the [release notes](docs/release-notes-0.3.0.md).

**New in 0.2.4:** the Detached notice now appears when the SR11 leaves your queue, and clearer third-party notices: exact source links for every bundled part and fuller credits. See the [release notes](https://github.com/vociferousklang/stream-sr11/releases/tag/v0.2.4).

**New in 0.2.3:** colour schemes now apply to the whole app. See the [release notes](https://github.com/vociferousklang/stream-sr11/releases/tag/v0.2.3).

**New in 0.2.2:** credits for FreeType, the Independent JPEG Group, MusicBrainz and the Cover Art Archive. See the [release notes](https://github.com/vociferousklang/stream-sr11/releases/tag/v0.2.2).

**New in 0.2.1:** the app has a new icon, the seven-bar spectrum mark. See the [release notes](https://github.com/vociferousklang/stream-sr11/releases/tag/v0.2.1).

**New in 0.2.0:** DLNA music-server discovery, browsing and playback. See the [release notes](https://github.com/vociferousklang/stream-sr11/releases/tag/v0.2.0) for details and [CHANGELOG.md](CHANGELOG.md) for earlier releases.

## Privacy and local data

- The library, favourites, listening history and playback safety log are stored under `~/Library/Application Support/Stream SR11`.
- The application communicates directly with the SR11 on your local network. It has no accounts, analytics or tracking.
- In DLNA mode the application discovers servers and reads lists and covers from the selected server without modifying it or saving what it reads. The SR11 fetches the selected music directly from the server; the Mac sends the track address.
- MusicBrainz artwork retrieval is initiated only on request. Artist, album and sometimes track names are sent to MusicBrainz, with images retrieved from the Cover Art Archive. These services also receive your internet address.
- The safety log records commands that were sent but not confirmed, preventing blind replay of uncertain commands. Do not delete it.
- The application does not modify the device firmware or files on the attached music drive.

For security-related reports, see [SECURITY.md](SECURITY.md).

## Technical architecture

```mermaid
flowchart TD
    UI["macOS · Swift / SwiftUI"] <-->|"Loopback HTTP / JSON + events"| Backend["Python control backend"]
    Backend <-->|"Read and update local data"| Cache["Local library and user state"]
    Backend <-->|"Local network · discovery and control"| SR11["FiiO SR11"]
    Drive["Attached music drive"] --> SR11
    Backend <-->|"Discovery and browsing"| Server["DLNA music server"]
    Server -->|"Media stream in DLNA mode"| SR11
    SR11 -->|"Digital audio"| HiFi["DAC / amplifier"]
```

The SwiftUI application provides the user interface; a bundled Python helper handles discovery, catalogue management and playback control. The helper exposes an authenticated loopback-only API to the Mac interface. The local device catalogue is stored in SQLite, separately from user-owned state. In DLNA mode the helper browses network music servers and manages the queue while the SR11 retrieves the audio directly.

See [Architecture](docs/architecture.md) for component responsibilities and the playback safety model.

## Building from source

Use an Apple silicon Mac with Xcode installed and opened at least once. The default build also needs Rust and Cargo with the `aarch64-apple-darwin` target. From the repository root, fetch the bundled Python runtime, XML parser and artwork dependencies (approximately 29 MB). The script verifies pinned SHA-256 fingerprints and keeps its installation inside the project.

```bash
macos/fetch_python.sh
macos/build_app.sh
```

The build script runs the Swift tests and creates `macos/build/Stream SR11.app`. It does not install or open the application. The resulting app is not notarised.

Global library search uses a local Rust helper. The build checks its architecture, signs it and runs a sample search before replacing the previous build. If the helper fails during use, Python handles the query and subsequent searches for that library session. Users of the built app need no Rust installation.

To build with Python search only, run `STREAMSR11_RUST_SEARCH=0 bash macos/build_app.sh`. Both builds use the same catalogue. The standalone development backend still defaults to Python.

If you extracted the source archive, initialise a local Git index in its folder with `git init` and `git add .` before preparing the release. No remote or commit is needed. The release checks use the index to identify source files.

To prepare the installer and matching source archive from a clean Git checkout on Apple Silicon, run `bash Prepare-0.3.0.command`. This runs tests and verifies the mounted disk image before exporting it under `dist`.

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

Bundled third-party components are documented in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). MusicBrainz and the Cover Art Archive provide optional artwork metadata and images.

## Independence and trademarks

Stream SR11 is an independent, unofficial application developed to provide interoperability with the FiiO SR11 network audio transport.

Stream SR11 is not affiliated with, endorsed by or sponsored by FiiO. FiiO and its associated product names are trademarks of their respective owners and are referenced solely to identify compatible hardware.
