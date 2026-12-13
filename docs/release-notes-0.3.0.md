# Stream SR11 0.3.0

Build 11 for Apple Silicon Macs running macOS 14 or later. The application
uses an ad hoc signature and has not been notarised by Apple.

## What's changed

Search ranks albums, artists, genres and tracks in a local Rust helper.
If the helper becomes unavailable, the backend retries the search in Python
and uses Python for the rest of that library session. No extra runtime
installation is needed to use the app.

Opening a library after its catalogue changed could show old albums beside
new tracks. The app now clears those caches when the library closes.
The connection manager also ignores late updates from a previous connection.
The local API now rejects ambiguous origins. Discovery filters announcements
by multicast group, and the DLNA reader rejects XML document types and
entity declarations, including when it repairs malformed track metadata.

## Updating

Quit Stream SR11 before replacing it in Applications. Your preferences,
library and history use the same location. No catalogue conversion is
required. These changes do not alter audio processing or add gapless playback.

To verify the image, place the accompanying checksum beside it and run
`shasum -a 256 -c Stream-SR11-0.3.0.dmg.sha256` from that directory.
Only use builds whose origin you trust.
