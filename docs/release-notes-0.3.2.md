# Stream SR11 0.3.2

Build 13 for Apple silicon Macs running macOS 14 or later.

## Search

If the Rust search helper stops responding, Stream SR11 continues searching
with Python. The log now records why it switched, including recognised errors
from the helper. Search terms stay out of the log.

## Packaging and testing

The app includes the Rust standard library licence notice from the compiler
used to build the search helper. Packaging checks the Rust version and reads
the app version and build number from the backend and Info.plist.

This release also fixes a macOS socket test and adds a script for running the macOS tests.
The experimental Rust connection, decoder and playback components remain off.

## Updating

Quit Stream SR11, including any preview copy, before replacing the app in
Applications. Your preferences, library and listening history stay in place.

The app is ad hoc signed and has not been notarised by Apple. Only install
builds you trust. Download the DMG and its checksum to the same directory,
then run this command there to verify the image.

```sh
shasum -a 256 -c Stream-SR11-0.3.2.dmg.sha256
```
