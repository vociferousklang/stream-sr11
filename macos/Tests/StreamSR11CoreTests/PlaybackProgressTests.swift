import Combine
import XCTest
@testable import StreamSR11Core

final class PlaybackProgressTests: XCTestCase {
    private func response(progress: Int?, estimated: Int? = nil, state: Int = 0,
                          freshness: String = "fresh", track: Int = 7) throws -> NowPlayingResponse {
        let json = """
        {"track_id": \(track), "pos_id": 1, "title": "T", "artist": "A", "album": "B",
         "state": \(state), "progress_ms": \(progress.map(String.init) ?? "null"),
         "work_mode": "LOCAL", "track_freshness": "fresh", "state_freshness": "fresh",
         "progress_freshness": "\(freshness)", "progress_provisional": false,
         "connected": true, "generation": 1, "disconnected_at": null,
         "conflict_reason": null, "estimated_progress_ms": \(estimated.map(String.init) ?? "null"),
         "stale_frame_count": 3, "duration_ms": 240000}
        """
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        return try decoder.decode(NowPlayingResponse.self, from: Data(json.utf8))
    }

    func testProgressTicksDoNotChangeTheStableResponse() throws {
        let first = try response(progress: 1000)
        let second = try response(progress: 2000, estimated: 2100, freshness: "stale")
        XCTAssertNotEqual(first, second)
        XCTAssertEqual(first.withoutProgress(), second.withoutProgress())
    }

    func testStableResponseStillTracksRealChanges() throws {
        let playing = try response(progress: 1000)
        XCTAssertNotEqual(playing.withoutProgress(), try response(progress: 1000, state: 1).withoutProgress())
        XCTAssertNotEqual(playing.withoutProgress(), try response(progress: 1000, track: 8).withoutProgress())
        XCTAssertEqual(playing.withoutProgress().durationMs, 240000)
        XCTAssertNil(playing.withoutProgress().progressMs)
    }

    func testDisplayProgressPrefersReportedOverEstimate() throws {
        XCTAssertEqual(try response(progress: 1000, estimated: 1500).displayProgressMs, 1000)
        XCTAssertEqual(try response(progress: nil, estimated: 1500).displayProgressMs, 1500)
        XCTAssertNil(try response(progress: nil).displayProgressMs)
    }

    @MainActor
    func testProgressPublishesOnlyChanges() {
        let progress = PlaybackProgress()
        var publications = 0
        let cancellable = progress.objectWillChange.sink { publications += 1 }
        XCTAssertTrue(progress.update(1000))
        XCTAssertFalse(progress.update(1000))
        XCTAssertTrue(progress.update(2000))
        XCTAssertTrue(progress.update(nil))
        XCTAssertFalse(progress.update(nil))
        XCTAssertEqual(publications, 3)
        cancellable.cancel()
    }
}
