import XCTest
@testable import StreamSR11Core

final class SeekRulesTests: XCTestCase {
    func testPositionStaysInsideTheSongAndOffTheEnd() {
        XCTAssertEqual(SeekRules.position(fraction: 0.5, durationMs: 200_000), 100_000)
        XCTAssertEqual(SeekRules.position(fraction: -0.2, durationMs: 200_000), 0)
        XCTAssertEqual(SeekRules.position(fraction: 1.4, durationMs: 200_000), 195_000)
        XCTAssertEqual(SeekRules.position(fraction: .nan, durationMs: 200_000), 0)
        XCTAssertEqual(SeekRules.position(fraction: 1, durationMs: 3_000), 0)
        XCTAssertEqual(SeekRules.position(fraction: 1, durationMs: 0), 0)
    }

    func testTinyMovesAreNotSent() {
        XCTAssertFalse(SeekRules.isWorthSending(from: 60_000, to: 61_999))
        XCTAssertTrue(SeekRules.isWorthSending(from: 60_000, to: 58_000))
        XCTAssertTrue(SeekRules.isWorthSending(from: nil, to: 1_000))
    }

    func testSkipNeverMovesBackwardsNearTheEnd() {
        XCTAssertEqual(SeekRules.skip(from: 60_000, by: 15_000, durationMs: 200_000), 75_000)
        XCTAssertEqual(SeekRules.skip(from: 190_000, by: 15_000, durationMs: 200_000), 195_000)
        XCTAssertNil(SeekRules.skip(from: 198_000, by: 15_000, durationMs: 200_000))
        XCTAssertEqual(SeekRules.skip(from: 5_000, by: -15_000, durationMs: 200_000), 0)
    }

    @MainActor
    func testHeldPositionIsShownUntilReleased() {
        let progress = PlaybackProgress(progressMs: 10_000)
        progress.hold(at: 90_000)
        progress.update(11_000)
        XCTAssertEqual(progress.displayMs, 90_000)
        XCTAssertEqual(progress.progressMs, 11_000)
        progress.release()
        XCTAssertEqual(progress.displayMs, 11_000)
    }
}
