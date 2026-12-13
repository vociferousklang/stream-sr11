import XCTest
@testable import StreamSR11Core

final class LibraryScanTests: XCTestCase {
    private func status(_ json: String) throws -> LibraryScanStatus {
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        return try decoder.decode(LibraryScanStatus.self, from: Data(json.utf8))
    }

    func testIdle() throws {
        let idle = try status(#"{"state":"idle"}"#)
        XCTAssertFalse(idle.isRunning)
        XCTAssertNil(idle.summary)
    }

    func testRunning() throws {
        let running = try status(#"""
        {"state":"running","host":"192.168.1.50","phase":"albums","fraction":0.42,
         "seconds_remaining":130,"songs":3000,"cancelling":false}
        """#)
        XCTAssertTrue(running.isRunning)
        XCTAssertEqual(running.activity, "Reading albums…")
        XCTAssertEqual(running.timeLeft, "About 3 minutes left")
        let stopping = try status(
            #"{"state":"running","phase":"albums","seconds_remaining":130,"cancelling":true}"#
        )
        XCTAssertEqual(stopping.activity, "Stopping…")
        XCTAssertNil(stopping.timeLeft)
        let short = try status(#"{"state":"running","phase":"genres","seconds_remaining":12}"#)
        XCTAssertEqual(short.timeLeft, "Less than a minute left")
    }

    func testReconnecting() throws {
        let retry = try status(#"{"state":"running","phase":"reconnecting","fraction":0}"#)
        XCTAssertEqual(retry.activity, "Reconnecting to restart the scan…")
        XCTAssertNil(retry.timeLeft)
    }

    func testFinishedWithRepeatedNames() throws {
        let finished = try status(#"""
        {"state":"finished","unchanged":false,
         "counts":{"tracks":60,"albums":5,"artists":3,"genres":5},
         "repeated_names":[{"kind":"album","name":"Greatest Hits"}]}
        """#)
        XCTAssertEqual(finished.summary, "Your library is ready, with 60 songs and 5 albums.")
        XCTAssertTrue(try XCTUnwrap(finished.repeatedNamesNote).contains("“Greatest Hits”"))
    }

    func testFailureCarriesItsMessage() throws {
        let failed = try status(
            #"{"state":"failed","code":"no_music","message":"No music.","detail":null}"#
        )
        XCTAssertEqual(failed.message, "No music.")
        XCTAssertNil(failed.summary)
    }

    func testAddressCheckIsToldApartFromAScan() throws {
        let check = try status(#"{"state":"finished","task":"address","host":"192.168.1.60"}"#)
        XCTAssertEqual(check.task, .address)
        XCTAssertNil(check.summary)
    }

    func testSearchResult() throws {
        let found = try JSONDecoder().decode(
            SR11Search.self, from: Data(#"{"addresses":["192.168.1.60"],"problem":null}"#.utf8)
        )
        XCTAssertEqual(found.addresses, ["192.168.1.60"])
    }
}
