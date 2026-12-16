import XCTest
@testable import StreamSR11Core

final class QueuePresentationTests: XCTestCase {
    private func snapshot(
        active: Bool = true, detached: Bool = false,
        completed: Bool = false, uncertain: Bool = false,
        detachReason: String? = nil,
        current: String? = "e2",
        upcoming: [(album: Int?, stale: Bool)] = [],
    ) throws -> QueueSnapshot {
        func entry(_ id: String, _ title: String, album: Int? = 1, stale: Bool = false) -> String {
            """
            {"entry_id": "\(id)", "device_track_id": 1, "title": "\(title)",
             "artist": "Artist", "album": "Album", "album_id": \(album.map(String.init) ?? "null"),
             "duration_ms": null, "track_number": null, "disc_number": null,
             "all_songs_position": 1, "all_songs_total": 10,
             "album_context_name": null, "album_context_position": null,
             "album_context_total": null, "generation_id": 2,
             "profile_key": "p", "stale": \(stale)}
            """
        }
        let currentJSON = current.map { entry($0, "Current") } ?? "null"
        let upcomingJSON = upcoming.enumerated().map {
            entry("u\($0.offset)", "Next", album: $0.element.album, stale: $0.element.stale)
        }.joined(separator: ", ")
        let json = """
        {"entries": [\(entry("e1", "One")), \(entry("e2", "Current"))],
         "order": ["e1", "e2"],
         "current_entry_id": \(current.map { "\"\($0)\"" } ?? "null"),
         "current": \(currentJSON),
         "requested_entry_id": null, "requested": null,
         "active": \(active), "upcoming": [\(upcomingJSON)], "shuffle": false,
         "repeat": "off", "mode": "managed", "generation_id": 2,
         "profile_key": "p", "completed": \(completed),
         "detached": \(detached), "uncertain": \(uncertain),
         \(detachReason.map { "\"detach_reason\": \"\($0)\"," } ?? "")
         "message": null, "last_device_track_id": null,
         "last_device_state": null, "last_request_id": null,
         "last_outcome": null, "stale_entries": 0, "updated_at": "now"}
        """
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        return try decoder.decode(QueueSnapshot.self, from: Data(json.utf8))
    }

    func testNextAlbumSkipsThePlayingOneAndUnavailableSongs() throws {
        let upcoming: [(album: Int?, stale: Bool)] = [(1, false), (nil, false), (2, true), (3, false), (4, false)]
        XCTAssertEqual(try snapshot(upcoming: upcoming).nextAlbumID(after: 1), 3)
        XCTAssertNil(try snapshot(upcoming: [(1, false)]).nextAlbumID(after: 1))
        XCTAssertNil(try snapshot(active: false, upcoming: upcoming).nextAlbumID(after: 1))
    }

    func testOwningQueueMarksCurrentEntryAsPlaying() throws {
        let queue = try snapshot()
        XCTAssertEqual(queue.role(of: "e2"), .playing)
        XCTAssertEqual(queue.role(of: "e1"), .other)
        XCTAssertNil(queue.currentEntryCaption)
        XCTAssertEqual(queue.statusText, "Queue active")
    }

    func testOfflineQueueDoesNotClaimPlayback() throws {
        let queue = try snapshot()
        XCTAssertEqual(queue.role(of: "e2", connected: false), .lastFromQueue)
        XCTAssertEqual(queue.statusText(connected: false), "Playback status unavailable")
        XCTAssertEqual(queue.statusText(connected: true), "Queue active")
    }

    func testDetachedQueueDoesNotClaimItsLastEntryIsPlaying() throws {
        let queue = try snapshot(active: false, detached: true)
        XCTAssertEqual(queue.role(of: "e2"), .lastFromQueue)
        XCTAssertEqual(queue.role(of: "e1"), .other)
        XCTAssertEqual(queue.currentEntryCaption, "Last track from the queue")
    }

    func testDetachedStatusTellsTheOwnerHowToResume() throws {
        let queue = try snapshot(active: false, detached: true)
        XCTAssertTrue(queue.statusText.hasPrefix("Detached"))
        XCTAssertTrue(queue.statusText.contains("press Play Queue"))
    }

    func testCompletedQueueTreatsCurrentEntryAsHistorical() throws {
        let queue = try snapshot(active: false, completed: true)
        XCTAssertEqual(queue.role(of: "e2"), .lastFromQueue)
        XCTAssertEqual(
            queue.statusText, "Queue finished — device playback may continue",
        )
    }

    func testInactiveAndUncertainStatusesAreUnchanged() throws {
        XCTAssertEqual(
            try snapshot(active: false).statusText,
            "Inactive — press Play Queue to start",
        )
        XCTAssertEqual(
            try snapshot(active: false, detached: true, uncertain: true).statusText,
            "Check playback on the SR11",
        )
    }

    func testNoCaptionWithoutACurrentEntry() throws {
        let queue = try snapshot(active: false, detached: true, current: nil)
        XCTAssertNil(queue.currentEntryCaption)
        XCTAssertEqual(queue.role(of: "e2"), .other)
    }

    // The backend clears `active` on every detach, so the Detached status
    // must come from the detach reason, never from `active`.
    func testUnexpectedTrackChangeShowsDetachedStatus() throws {
        let queue = try snapshot(
            active: false, detached: true, detachReason: "device_moved",
        )
        XCTAssertTrue(queue.deviceMovedOutsideQueue)
        XCTAssertEqual(
            ListeningStatus.resolve(
                connected: true, uncertain: false,
                queueDetached: queue.deviceMovedOutsideQueue, hasTrack: true,
            ),
            .detached,
        )
    }

    func testOwnersOwnDetachDoesNotShowDetachedStatus() throws {
        for reason in ["owner_selection", "removed_current"] {
            let queue = try snapshot(
                active: false, detached: true, detachReason: reason,
            )
            XCTAssertFalse(queue.deviceMovedOutsideQueue, reason)
            // The queue screen still shows it as detached.
            XCTAssertTrue(queue.statusText.hasPrefix("Detached"), reason)
        }
    }

    func testFinishedOrUncertainQueueDoesNotShowDetachedStatus() throws {
        XCTAssertFalse(try snapshot(
            active: false, detached: true, completed: true,
            detachReason: "device_moved",
        ).deviceMovedOutsideQueue)
        XCTAssertFalse(try snapshot(
            active: false, detached: true, uncertain: true,
            detachReason: "device_moved",
        ).deviceMovedOutsideQueue)
    }

    func testAttachedOrOlderBackendSnapshotDoesNotShowDetachedStatus() throws {
        let attached = try snapshot()
        XCTAssertNil(attached.detachReason)
        XCTAssertFalse(attached.deviceMovedOutsideQueue)
        // A backend without `detach_reason` decodes and shows no chip.
        XCTAssertFalse(
            try snapshot(active: false, detached: true).deviceMovedOutsideQueue,
        )
    }

    func testShuffleLabelStatesTheSettingInWords() throws {
        let off = try snapshot()
        XCTAssertEqual(off.shuffleLabel, "Shuffle: Off")
        let json = try JSONEncoder().encode(off)
        var object = try XCTUnwrap(
            JSONSerialization.jsonObject(with: json) as? [String: Any],
        )
        object["shuffle"] = true
        let on = try JSONDecoder().decode(
            QueueSnapshot.self,
            from: JSONSerialization.data(withJSONObject: object),
        )
        XCTAssertEqual(on.shuffleLabel, "Shuffle: On")
    }
}
