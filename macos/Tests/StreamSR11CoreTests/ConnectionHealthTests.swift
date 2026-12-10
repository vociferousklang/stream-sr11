import XCTest
@testable import StreamSR11Core

final class ConnectionHealthTests: XCTestCase {
    private func status(_ state: String, connected: Bool) -> ServiceStatusResponse {
        ServiceStatusResponse(
            state: state,
            device: DeviceStatusResponse(host: "127.0.0.1", port: 12100, profile: "test"),
            connected: connected, generation: 1, observationActive: connected,
            observationSuspended: false, busy: false, blockingUncertainty: false,
            pendingCommit: false, journalRevision: 1, lastError: nil,
            journalAvailable: true
        )
    }

    func testLostConnectionIsNotShownAsConnected() {
        XCTAssertEqual(
            ConnectionHealth.assess(status("running", connected: false), isConnecting: false),
            .lost
        )
    }

    func testConnectingIsNotReportedAsLost() {
        XCTAssertEqual(
            ConnectionHealth.assess(status("running", connected: false), isConnecting: true),
            .unchanged
        )
    }

    func testOtherStates() {
        XCTAssertEqual(
            ConnectionHealth.assess(status("running", connected: true), isConnecting: true),
            .connected
        )
        XCTAssertEqual(
            ConnectionHealth.assess(status("stopped", connected: false), isConnecting: false),
            .stopped
        )
        XCTAssertEqual(
            ConnectionHealth.assess(status("starting", connected: false), isConnecting: false),
            .unchanged
        )
    }
}
