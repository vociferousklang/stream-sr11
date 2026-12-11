import XCTest
@testable import StreamSR11Core

final class TechnicalDetailsTests: XCTestCase {
    private func track(_ id: Int, ms: Int? = nil, hz: Int? = nil, bits: Int? = nil,
                       kbps: Int? = nil, channels: Int? = nil, dsd: Bool? = nil) -> TrackSummary {
        TrackSummary(
            id: id, generationId: 1, deviceProfileKey: "p", deviceTrackId: id,
            albumId: 1, title: "T\(id)", artist: "A", album: "B", genre: nil,
            albumArtist: nil, durationMs: ms, trackNumber: nil, discNumber: nil,
            sampleRateHz: hz, bitDepth: bits, bitRateKbps: kbps,
            channelCount: channels, isSacd: nil, isCue: nil, isDsd: dsd,
            fileFormat: nil,
        )
    }

    func testUnknownAlbumClaimsNothing() {
        let summary = AlbumTechnicalSummary(tracks: [track(1), track(2)])
        XCTAssertEqual(summary.knownCount, 0)
        XCTAssertTrue(summary.facts.isEmpty)
        XCTAssertFalse(summary.isComplete)
        XCTAssertTrue(track(1).technicalFacts.isEmpty)
    }

    func testPartlyKnownAlbumSaysSo() {
        let summary = AlbumTechnicalSummary(tracks: [
            track(1, ms: 147_000, hz: 44_100, bits: 16, kbps: 1411, channels: 2, dsd: false),
            track(2),
        ])
        XCTAssertEqual(summary.knownCount, 1)
        XCTAssertFalse(summary.isComplete)
        XCTAssertEqual(summary.facts, [
            TechnicalFact(label: "Quality", value: "16-bit / 44.1 kHz"),
            TechnicalFact(label: "Type", value: "PCM"),
            TechnicalFact(label: "Channels", value: "Stereo"),
            TechnicalFact(label: "Uncompressed bitrate", value: "1411 kbps"),
            TechnicalFact(label: "Length so far", value: "2 min"),
        ])
    }

    func testMixedAlbumCountsEachQuality() {
        let summary = AlbumTechnicalSummary(tracks: [
            track(1, ms: 60_000, hz: 2_822_400, bits: 1, kbps: 5645, channels: 2, dsd: true),
            track(2, ms: 60_000, hz: 96_000, bits: 24, kbps: 3000, channels: 2, dsd: false),
            track(3, ms: 180_000, hz: 96_000, bits: 24, kbps: 2000, channels: 2, dsd: false),
        ])
        XCTAssertTrue(summary.isComplete)
        XCTAssertEqual(summary.facts.first?.value, "24-bit / 96 kHz (2), DSD64 (1)")
        XCTAssertEqual(summary.facts.last, TechnicalFact(label: "Total length", value: "5 min"))
    }

    func testDsdNames() {
        XCTAssertEqual(StreamSR11Format.dsdName(5_644_800), "DSD128")
        XCTAssertEqual(StreamSR11Format.dsdName(176_400), "DSD")
        XCTAssertEqual(StreamSR11Format.dsdName(nil), "DSD")
    }
}
