import XCTest
@testable import StreamSR11Core

final class WaveformCoverTests: XCTestCase {
    func testMetadataIsStableAcrossFormattingChanges() {
        let cover = WaveformCover(title: "Café", artist: "Élan")
        XCTAssertEqual(cover, WaveformCover(title: " CAFE\u{301} ", artist: "élan"))
        XCTAssertEqual(WaveformCover(title: "10", artist: "Various Artists").palette, 11)
        XCTAssertEqual(WaveformCover(title: "A", artist: nil), WaveformCover(title: "A", artist: ""))
    }

    func testTitlesAndArtistsBothVaryTheWaveform() {
        let a = WaveformCover(title: "Live", artist: "North")
        XCTAssertNotEqual(a.levels, WaveformCover(title: "Live", artist: "South").levels)
        XCTAssertNotEqual(a.levels, WaveformCover(title: "Solo", artist: "North").levels)
    }

    func testVarietyAndBounds() {
        let covers = (0..<256).map { WaveformCover(title: "Track \($0)", artist: "Artist") }
        XCTAssertEqual(Set(covers.map(\.palette)), Set(0..<12))
        XCTAssertEqual(Set(covers.map(\.levels)).count, covers.count)
        for cover in covers {
            XCTAssertEqual(cover.levels.count, 30)
            XCTAssertTrue(cover.levels.allSatisfy { $0 > 0 && $0 <= 1 })
            XCTAssertTrue((0.3...0.72).contains(cover.playhead))
        }
    }
}
