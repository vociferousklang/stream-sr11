import XCTest
@testable import StreamSR11Core

final class UncertaintyResolutionTests: XCTestCase {
    func testDecisionRawValuesMatchBackendJournal() {
        XCTAssertEqual(
            UncertaintyDecision.allCases.map(\.rawValue),
            ["effect_observed", "no_effect_observed", "abandoned"],
        )
    }

    func testResolutionRequiresIntentAndNonEmptyBoundedNote() {
        XCTAssertNil(UncertaintyResolution(
            intentID: "", decision: .abandoned, note: "seen",
        ))
        XCTAssertNil(UncertaintyResolution(
            intentID: "intent-u", decision: .abandoned, note: "  \n ",
        ))
        XCTAssertNil(UncertaintyResolution(
            intentID: "intent-u", decision: .abandoned,
            note: String(repeating: "x", count: 501),
        ))
        XCTAssertNotNil(UncertaintyResolution(
            intentID: "intent-u", decision: .abandoned,
            note: String(repeating: "x", count: 500),
        ))
    }

    func testRequestBodyIsTrimmedAndCarriesNoPlaybackFields() throws {
        let resolution = try XCTUnwrap(UncertaintyResolution(
            intentID: "intent-u", decision: .noEffectObserved,
            note: "  still playing  ",
        ))
        XCTAssertEqual(resolution.requestBody, [
            "intent_id": "intent-u",
            "decision": "no_effect_observed",
            "note": "still playing",
        ])
    }

    func testDecodesBackendReconcileResponse() throws {
        // Captured from the Python backend's /v1/uncertainty/reconcile output.
        let json = """
        {"reconciliation": {"intent_id": "intent-u", "request_id": "req-u",
          "description": "toggle", "decision": "no_effect_observed",
          "note": "still playing", "journal_revision": 6,
          "blocking_uncertainty": false, "observation_restored": false,
          "reconnect_required": true, "restore_error": null},
         "uncertainty": {"available": true, "revision": 6,
          "pending_commit": false, "blocking": [], "error": null},
         "status": {"state": "running",
          "device": {"host": "127.0.0.1", "port": 12100, "profile": "test"},
          "connected": true, "generation": 1, "observation_active": true,
          "observation_suspended": false, "busy": false,
          "blocking_uncertainty": false, "pending_commit": false,
          "journal_revision": 6, "last_error": null,
          "journal_available": true}}
        """
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        let response = try decoder.decode(
            ReconcileUncertaintyResponse.self, from: Data(json.utf8),
        )
        XCTAssertEqual(response.reconciliation.intentId, "intent-u")
        XCTAssertEqual(response.reconciliation.decision, "no_effect_observed")
        XCTAssertTrue(response.reconciliation.reconnectRequired)
        XCTAssertFalse(response.reconciliation.blockingUncertainty)
        XCTAssertTrue(response.uncertainty.blocking.isEmpty)
        XCTAssertFalse(response.status.blockingUncertainty)
    }

    func testReconcileErrorsAreNotAmbiguousWrites() {
        let refused = StreamSR11APIError.server(
            status: 409, code: "reconciliation_refused", message: "no",
        )
        XCTAssertFalse(refused.isAmbiguousAfterSubmission)
    }
}

final class PendingCommitRecoveryTests: XCTestCase {
    private func decoder() -> JSONDecoder {
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        return decoder
    }

    func testUncertaintyReportDecodesPendingIntentAndOlderShape() throws {
        let withPending = """
        {"available": true, "revision": 9, "pending_commit": true,
         "blocking": [], "error": null,
         "pending": {"intent_id": "intent-p", "request_id": "req-p",
          "state": "confirmed", "description": "toggle", "attempt_count": 1,
          "durable": false, "generation": 1, "failure_reason": null}}
        """
        let report = try decoder().decode(
            UncertaintyResponse.self, from: Data(withPending.utf8),
        )
        XCTAssertTrue(report.pendingCommit)
        XCTAssertEqual(report.pending?.intentId, "intent-p")
        XCTAssertEqual(report.pending?.state, "confirmed")

        let older = """
        {"available": true, "revision": 9, "pending_commit": false,
         "blocking": [], "error": null}
        """
        let plain = try decoder().decode(
            UncertaintyResponse.self, from: Data(older.utf8),
        )
        XCTAssertNil(plain.pending)
    }

    func testDecodesBackendRecoverCommitResponse() throws {
        let json = """
        {"recovery": {"intent_id": "intent-p", "request_id": "req-p",
          "description": "toggle", "state": "confirmed",
          "journal_revision": 11, "blocking_uncertainty": false,
          "observation_restored": true, "reconnect_required": false,
          "restore_error": null},
         "uncertainty": {"available": true, "revision": 11,
          "pending_commit": false, "blocking": [], "error": null,
          "pending": null},
         "status": {"state": "running",
          "device": {"host": "127.0.0.1", "port": 12100, "profile": "test"},
          "connected": true, "generation": 1, "observation_active": true,
          "observation_suspended": false, "busy": false,
          "blocking_uncertainty": false, "pending_commit": false,
          "journal_revision": 11, "last_error": null,
          "journal_available": true}}
        """
        let response = try decoder().decode(
            RecoverPendingCommitResponse.self, from: Data(json.utf8),
        )
        XCTAssertEqual(response.recovery.state, "confirmed")
        XCTAssertFalse(response.recovery.blockingUncertainty)
        XCTAssertFalse(response.uncertainty.pendingCommit)
        XCTAssertNil(response.uncertainty.pending)
    }
}
