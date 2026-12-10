import XCTest
@testable import StreamSR11Core

final class AlbumContextTests: XCTestCase {
    private func track(_ id: Int, _ title: String) -> TrackSummary {
        TrackSummary(
            id: id, generationId: 1, deviceProfileKey: "sr11",
            deviceTrackId: id, albumId: 10, title: title, artist: "Artist",
            album: "Album", genre: nil, albumArtist: nil, durationMs: 1000,
            trackNumber: nil, discNumber: nil, sampleRateHz: nil, bitDepth: nil,
            bitRateKbps: nil, channelCount: nil, isSacd: nil, isCue: nil,
            isDsd: nil, fileFormat: nil,
        )
    }

    func testStartsAtTheCurrentTrackInAlbumOrder() {
        let tracks = [track(5, "C"), track(2, "A"), track(9, "B")]
        let items = AlbumContext.remaining(of: tracks, currentTrackID: 2)
        XCTAssertEqual(items.map(\.track.id), [2, 9])
        XCTAssertEqual(items.map(\.position), [2, 3])
        XCTAssertEqual(items.map(\.isCurrent), [true, false])
    }

    func testWholeAlbumWhenTheCurrentTrackIsNotOnIt() {
        let tracks = [track(5, "C"), track(2, "A")]
        let items = AlbumContext.remaining(of: tracks, currentTrackID: 42)
        XCTAssertEqual(items.map(\.track.id), [5, 2])
        XCTAssertFalse(items.contains { $0.isCurrent })
        XCTAssertTrue(AlbumContext.remaining(of: [], currentTrackID: 1).isEmpty)
    }
}
