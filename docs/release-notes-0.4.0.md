# Stream SR11 0.4.0

Build 16 for Apple silicon Macs running macOS 14 or later.

## Saved playlists

Create, rename and delete playlists from the sidebar's Playlists section.
Add albums and songs from their right-click menus, drag songs into order and
play a playlist through the queue. Playlists are kept on this Mac and keep
their songs after a new scan. They hold songs from the SR11's drive only.

## DLNA favourites and controls

Heart songs and albums on DLNA servers. They appear under From DLNA Servers
in Favourites and play from there. DLNA playback now also shows in the mini
player and the menu bar, with controls, seeking and a heart for the current
song. Favourites for the SR11's drive are unchanged.

## New version check

When the app opens, it asks GitHub whether a newer version has been
published. If there is one, it offers to open the download page. You can
also choose **Check for Updates…** in the app menu or in **Settings →
Updates**, where the check at opening can be turned off. Nothing is
downloaded or installed automatically, and your library, favourites,
history, covers and settings are not changed.

## Other changes

The switched-off Rust connection, decoder, playback and DLNA experiments
have been removed. The Rust search helper and its Python fallback are
unchanged.

## Updating

Quit Stream SR11, including any preview copy, before replacing the app in
Applications. Your preferences, library, playlists and listening history
stay in place. This is the last update you need to look for yourself: from
now on the app tells you when a new version is out.

The app is ad hoc signed and has not been notarised by Apple. Only install
builds you trust. Download the DMG and its checksum to the same directory,
then run this command there to verify the image.

```sh
shasum -a 256 -c Stream-SR11-0.4.0.dmg.sha256
```
