import XCTest
@testable import StreamSR11Core

final class LibraryFeaturesTests: XCTestCase {
    private func album(_ id: Int, _ name: String, artist: String?,
                       genres: [String]?) -> AlbumSummary {
        AlbumSummary(
            id: id, name: name, artist: artist, trackCount: 1,
            durationMs: nil, ambiguous: false,
            artwork: ArtworkRef(available: false, thumbnailUrl: nil,
                                sha256: nil, width: nil, height: nil),
            genreGroups: genres
        )
    }

    private var albums: [AlbumSummary] {
        [
            album(1, "Abbey", artist: "The Beatles", genres: ["Rock"]),
            album(2, "Blue", artist: "Thornley", genres: ["Jazz"]),
            album(3, "Cuts", artist: nil, genres: ["Unknown"]),
            album(4, "Mix", artist: "Abba", genres: ["Jazz", "Rock"]),
            album(5, "Old", artist: "Thornley", genres: nil),
        ]
    }

    func testGenreChoicesCountAlbumsWithUnknownLast() {
        XCTAssertEqual(AlbumBrowsing.genres(in: albums), [
            GenreChoice(name: "Jazz", albumCount: 2),
            GenreChoice(name: "Rock", albumCount: 2),
            GenreChoice(name: "Unknown", albumCount: 1),
        ])
    }

    func testFilterAndSort() {
        func ids(_ genre: String?, _ sort: AlbumSort) -> [Int] {
            AlbumBrowsing.arrange(albums, genre: genre, sort: sort).map(\.id)
        }
        XCTAssertEqual(ids(nil, .name), [1, 2, 3, 4, 5])
        XCTAssertEqual(ids("Rock", .name), [1, 4])
        // "The" is ignored, ties keep the name order, no artist goes last.
        XCTAssertEqual(ids(nil, .artist), [4, 1, 2, 5, 3])
        XCTAssertEqual(ids("Gone", .artist), [])
    }

    func testFavouritesDecoding() throws {
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        let value = try decoder.decode(FavouritesResponse.self, from: Data("""
        {"albums": [], "artists": [], "tracks": [], "album_ids": [3],
         "artist_ids": [], "track_ids": [7, 8],
         "missing": [{"kind": "album", "name": "X", "artist": null, "album": null}]}
        """.utf8))
        XCTAssertTrue(value.contains(.album, id: 3))
        XCTAssertTrue(value.contains(.track, id: 8))
        XCTAssertFalse(value.contains(.artist, id: 3))
        XCTAssertEqual(value.missing.first?.name, "X")
    }

    func testPlayedTime() {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(identifier: "UTC")!
        let now = ISO8601DateFormatter().date(from: "2026-12-10T15:00:00Z")!
        func text(_ value: String) -> String {
            PlayedTime.text(value, now: now, calendar: calendar,
                            locale: Locale(identifier: "en_GB"))
        }
        XCTAssertEqual(text("2026-12-10T14:59:40+00:00"), "Just now")
        XCTAssertEqual(text("2026-12-10T14:48:00+00:00"), "12 min ago")
        XCTAssertEqual(text("2026-12-10T09:05:00+00:00"), "Today 09:05")
        XCTAssertEqual(text("2026-12-09T21:40:00+00:00"), "Yesterday 21:40")
        XCTAssertEqual(text("2026-12-01T21:40:00+00:00"), "1 Dec 2026")
        XCTAssertEqual(text("nonsense"), "")
    }
}
