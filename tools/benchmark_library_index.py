"""Synthetic catalogue for packaged search tests."""


def fixture(count, mixed):
    for i in range(0, count, 12):
        tracks = []
        for j in range(i, i + 12):
            title = f"Song {j:04}"
            artist = f"Artist {i % 20}"
            if mixed:
                title = ("Blue Sky", "Jóga", "東京", "The Song", "A/B", "Song")[j % 6] + f" {j:04}"
                artist = ("AC/DC", "MØ", "Artist 1", "Giles Marsh")[i // 12 % 4]
            tracks.append((title, artist, {"genre": "Jazz"}))
        yield f"Album {i:04}", tracks
