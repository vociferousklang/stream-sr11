# Architecture

Stream SR11 separates the macOS interface, local control and catalogue services, and the physical audio playback path.

## Components

| Component | Responsibility |
| --- | --- |
| [macos/Sources/StreamSR11](../macos/Sources/StreamSR11/) | SwiftUI application, library navigation, appearance, playback and setup views. |
| [macos/Sources/StreamSR11Core](../macos/Sources/StreamSR11Core/) | API models, helper lifecycle, connection health and playback presentation logic. |
| [tools/macos_backend.py](../tools/macos_backend.py) | Starts the Python helper and the secured local API; cached browsing is available offline and a live service is created on explicit connection. |
| [streamsr11/http_api.py](../streamsr11/http_api.py) | Loopback-only HTTP/JSON and server-sent events adapter for the service. |
| [streamsr11/](../streamsr11/) | Device discovery, protocol/client, catalogue import and query, playback, queue, metadata and persistence. |
| [streamsr11/dlna.py](../streamsr11/dlna.py) and [streamsr11/dlna_player.py](../streamsr11/dlna_player.py) | DLNA music-server discovery and browsing, renderer control and application-managed playback queue. |
| [rust/search/](../rust/search/) and [streamsr11/rust_search.py](../streamsr11/rust_search.py) | Bundled local search helper and its Python integration; Python remains the fallback when the helper fails. |
| [tests/](../tests/) and [macos/Tests/](../macos/Tests/) | Python and Swift tests, invented fixtures and a simulated device. |

## Data and control flow

```mermaid
flowchart LR
    UI["SwiftUI interface"] <-->|"Authenticated local API"| Helper["Python helper"]
    Helper <-->|"Catalogue queries and import"| DB["SQLite catalogue"]
    Helper <-->|"Local search queries"| Search["Rust search helper"]
    Helper <-->|"User preferences, history and safety state"| Local["Local user data"]
    Helper <-->|"Discovery and control"| Device["SR11"]
    Storage["Attached drive"] --> Device
    Helper <-->|"Discovery and browsing"| Server["DLNA music server"]
    Server -->|"Media stream in DLNA mode"| Device
    Device -->|"Audio"| DAC["DAC / amplifier"]
```

- The application starts its bundled helper and receives its connection information through a local handshake. The local HTTP API is restricted to loopback and uses a bearer token.
- The SR11 is reached over the local network. A live connection is established explicitly; cached browsing does not require a live device.
- A catalogue refresh publishes a complete generation rather than a partially imported library. The device catalogue is separate from user-owned state.
- The production build uses the Rust helper to rank local library search results. If it fails, the Python backend retries the query and uses Python search for the remainder of the library session. Other Rust components in the repository should not be assumed to replace their Python counterparts in the distributed app.
- Technical audio details are recorded from device-reported information during playback; they are not a direct measurement of audio output quality.
- MusicBrainz artwork enrichment is optional and contacts external metadata services only when requested.
- [Album info](../streamsr11/album_info.py) is optional and off by default. The app reads the saved copy first and asks the helper to go online only after the user has turned lookups on. A lookup has two steps, so the date, label and introduction can be shown before the much larger credits arrive. The app also asks for the next album in the queue once the playing one is done. It shares the artwork search's matching, rejected releases and request pace, and saves one document per album in `album-info.sqlite`. It never contacts the SR11.
- DLNA browsing reads lists and covers from the selected music server without saving them. The helper sends media addresses to the SR11, which retrieves the audio from the server directly. The DLNA queue is managed by the app; the Mac must remain awake and the app open for queue progression.

## Playback safety

The local playback service tracks command outcomes and uncertain state. Commands that cannot be confirmed are recorded in a durable safety log to avoid blindly repeating them. A user should verify the device's actual state before retrying an uncertain action.

The SR11, not the Mac, performs audio playback. The application does not modify its firmware or the music files on its attached drive.

## Scope

This is a high-level guide to the current codebase, not a guarantee of compatibility across all firmware and network configurations. Consult the implementation and tests for the exact behaviour of individual components.
