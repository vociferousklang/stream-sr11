# Stream SR11 0.3.3

Build 14 for Apple silicon Macs running macOS 14 or later.

## Library scans

If a connection drops or a read times out during a scan, Stream SR11 waits
two seconds and tries once more from the beginning. You can cancel while
it reconnects. Your previous library stays available until a complete scan
succeeds. If the second attempt fails, check the connection and scan again.

## Playback and queue

Music may keep playing on the SR11 when your Mac loses its connection.
Choose Reconnect to pick up the current track. Stream SR11 waits for a
fresh track report before moving the queue or showing the Detached notice.
Time spent offline no longer counts toward deciding that the final song
has finished. Reconnecting does not repeat playback commands.

The Mac app ignores late status and storage responses from the previous
connection. The experimental Rust connection, decoder and playback
components remain disabled.

## Updating

Quit Stream SR11, including any preview copy, before replacing the app in
Applications. Your preferences, library and listening history stay in place.

The app is ad hoc signed and has not been notarised by Apple. Only install
builds you trust. Download the DMG and its checksum to the same directory,
then run this command there to verify the image.

```sh
shasum -a 256 -c Stream-SR11-0.3.3.dmg.sha256
```
