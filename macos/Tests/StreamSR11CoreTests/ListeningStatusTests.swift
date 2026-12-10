import XCTest
@testable import StreamSR11Core

final class ListeningStatusTests: XCTestCase {
    func testUncertaintyOutranksEverything() {
        XCTAssertEqual(ListeningStatus.resolve(connected: true, uncertain: true, queueDetached: true, hasTrack: true), .unconfirmed)
        XCTAssertEqual(ListeningStatus.resolve(connected: false, uncertain: true, queueDetached: false, hasTrack: false), .unconfirmed)
    }

    func testOfflineBeforeDetached() {
        XCTAssertEqual(ListeningStatus.resolve(connected: false, uncertain: false, queueDetached: true, hasTrack: true), .offline)
    }

    func testDetachedAndConfirmed() {
        XCTAssertEqual(ListeningStatus.resolve(connected: true, uncertain: false, queueDetached: true, hasTrack: true), .detached)
        XCTAssertEqual(ListeningStatus.resolve(connected: true, uncertain: false, queueDetached: false, hasTrack: true), .confirmed)
        XCTAssertNil(ListeningStatus.resolve(connected: true, uncertain: false, queueDetached: false, hasTrack: false))
    }

    func testStatusColoursComeFromTheFixedPalette() {
        XCTAssertEqual(ListeningStatus.detached.colour(in: .dark), StatusPalette.dark.detached)
        XCTAssertEqual(ListeningStatus.unconfirmed.colour(in: .light), StatusPalette.light.unconfirmed)
        for status in [ListeningStatus.confirmed, .unconfirmed, .detached, .offline] {
            XCTAssertFalse(status.label.isEmpty)
            XCTAssertFalse(status.systemImage.isEmpty)
        }
    }

    func testPromptsForTheFourMiniPlayerStates() {
        XCTAssertNil(ListeningStatus.confirmed.promptMessage)
        XCTAssertNil(ListeningStatus.confirmed.promptAction(canResolve: true))
        XCTAssertEqual(ListeningStatus.detached.promptAction(canResolve: false), .playQueue)
        XCTAssertEqual(ListeningStatus.offline.promptAction(canResolve: false), .connect)
        XCTAssertNotNil(ListeningStatus.unconfirmed.promptMessage)
    }

    func testResolveOfferedOnlyWhenSomethingCanBeResolved() {
        XCTAssertEqual(ListeningStatus.unconfirmed.promptAction(canResolve: true), .resolve)
        XCTAssertNil(ListeningStatus.unconfirmed.promptAction(canResolve: false))
        XCTAssertEqual(ListeningPromptAction.resolve.title, "Resolve…")
    }
}
