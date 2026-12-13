# Stream SR11 0.3.1

Build 12 for Apple silicon Macs running macOS 14 or later.

## Appearance

Album Art, Neon Frost, Graphite, Valve and Daylight now use translucent panels
across the library and play queue. The sidebar and playback bars use frosted
materials. Each theme keeps its own colours, and Album Art follows the cover.

Open **Settings → Appearance** to choose a theme and adjust **Glass** from
Clear to Frosted. If **Reduce Transparency** is enabled in macOS under
**System Settings → Accessibility → Display**, panels are solid and the
Glass slider is disabled.

This update leaves playback, audio processing and library storage unchanged.

## Updating

Quit Stream SR11, including any preview copy, before replacing the app in
Applications. Your preferences, library and listening history stay in place.

The app is ad hoc signed and has not been notarised by Apple. Only install
builds you trust. Download the DMG and its checksum to the same directory,
then run this command there to verify the image.

```sh
shasum -a 256 -c Stream-SR11-0.3.1.dmg.sha256
```
