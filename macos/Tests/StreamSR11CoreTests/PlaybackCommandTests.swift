import XCTest
@testable import StreamSR11Core

private func nowPlaying() -> NowPlayingResponse {
    NowPlayingResponse(
        trackId: 1, posId: 1, title: "Track", artist: "Artist",
        album: "Album", state: 0, progressMs: 1000, workMode: "LOCAL",
        trackFreshness: "fresh", stateFreshness: "fresh",
        progressFreshness: "fresh", progressProvisional: false,
        connected: true, generation: 1, disconnectedAt: nil,
        conflictReason: nil, estimatedProgressMs: 1000,
        staleFrameCount: 0, durationMs: 240000,
    )
}

private func confirmedResult() -> CommandResultResponse {
    CommandResultResponse(
        requestId: "req", intentId: "intent", operation: "play",
        state: "confirmed", generation: 1, transmissionPossible: true,
        deviceConfirmed: true, durable: true, effect: "playing",
        reason: nil, startedAt: 1.0, finishedAt: 1.1,
        observationRestored: true, restoreError: nil,
        nowPlaying: nowPlaying(),
    )
}

private func confirmedOutcome() -> DurableCommandOutcomeResponse {
    DurableCommandOutcomeResponse(
        requestId: "req", intentId: "intent", description: "play",
        state: "confirmed", generation: 1, transmissionPossible: true,
        deviceConfirmed: true, durable: true, reason: nil,
        createdAt: 1.0, finishedAt: 1.1, journalRevision: 1,
        pendingCommit: false,
    )
}

private final class FakeSender: PlaybackCommandSending, @unchecked Sendable {
    var sendCalls = 0
    var outcomeCalls = 0
    var sendError: Error?
    var result: CommandResultResponse?
    var outcomes: [DurableCommandOutcomeResponse?] = []
    var sendDelayNanos: UInt64 = 0

    func send(_ operation: PlaybackOperation,
              requestID: String) async throws -> CommandResultResponse {
        sendCalls += 1
        if sendDelayNanos > 0 {
            try? await Task.sleep(nanoseconds: sendDelayNanos)
        }
        if let sendError { throw sendError }
        return result ?? confirmedResult()
    }

    func commandOutcome(requestID: String) async throws
        -> DurableCommandOutcomeResponse? {
        outcomeCalls += 1
        guard !outcomes.isEmpty else { return nil }
        return outcomes.removeFirst()
    }
}

final class PlaybackCommandTests: XCTestCase {
    private func coordinator(_ sender: FakeSender) -> PlaybackCommandCoordinator {
        PlaybackCommandCoordinator(
            sender: sender, sleeper: { _ in }, maxAttempts: 3,
        )
    }

    func testDelayedResponseIsConfirmed() async {
        let sender = FakeSender()
        sender.sendDelayNanos = 1_000_000
        let outcome = await coordinator(sender).submit(
            .play, requestID: "req",
        )
        XCTAssertEqual(outcome, .confirmed)
        XCTAssertEqual(sender.sendCalls, 1)
        XCTAssertEqual(sender.outcomeCalls, 0)
    }

    func testLostResponseReconcilesByRequestID() async {
        let sender = FakeSender()
        sender.sendError = StreamSR11APIError.transport("response lost")
        sender.outcomes = [confirmedOutcome()]
        let outcome = await coordinator(sender).submit(
            .play, requestID: "req",
        )
        XCTAssertEqual(outcome, .confirmed)
        XCTAssertEqual(sender.sendCalls, 1)
        XCTAssertGreaterThanOrEqual(sender.outcomeCalls, 1)
    }

    func testUnresolvedOutcomeStaysUncertainWithoutResubmission() async {
        let sender = FakeSender()
        sender.sendError = StreamSR11APIError.transport("response lost")
        let outcome = await coordinator(sender).submit(
            .play, requestID: "req",
        )
        guard case .uncertain = outcome else {
            return XCTFail("expected uncertain, got \(outcome)")
        }
        XCTAssertEqual(sender.sendCalls, 1)
        XCTAssertEqual(sender.outcomeCalls, 3)
    }

    func testDefinitivePreWriteFailureDoesNotReconcile() async {
        let sender = FakeSender()
        sender.sendError = StreamSR11APIError.server(
            status: 409, code: "service_busy", message: "busy",
        )
        let outcome = await coordinator(sender).submit(
            .play, requestID: "req",
        )
        guard case .failed = outcome else {
            return XCTFail("expected failed, got \(outcome)")
        }
        XCTAssertEqual(sender.sendCalls, 1)
        XCTAssertEqual(sender.outcomeCalls, 0)
    }

    func testStaleSelectionIsReportedWithoutReconciliation() async {
        let sender = FakeSender()
        sender.sendError = StreamSR11APIError.server(
            status: 409, code: "stale_selection", message: "stale",
        )
        let outcome = await coordinator(sender).submit(
            .play, requestID: "req",
        )
        guard case .stale = outcome else {
            return XCTFail("expected stale, got \(outcome)")
        }
        XCTAssertEqual(sender.sendCalls, 1)
        XCTAssertEqual(sender.outcomeCalls, 0)
    }

    func testUncertaintyBlockedIsReportedAsUncertain() async {
        let sender = FakeSender()
        sender.sendError = StreamSR11APIError.server(
            status: 409, code: "uncertainty_blocked", message: "blocked",
        )
        let outcome = await coordinator(sender).submit(
            .play, requestID: "req",
        )
        guard case .uncertain = outcome else {
            return XCTFail("expected uncertain, got \(outcome)")
        }
        XCTAssertEqual(sender.sendCalls, 1)
        XCTAssertEqual(sender.outcomeCalls, 0)
    }

    func testConfirmedWithoutDurableStateIsUncertain() async {
        let sender = FakeSender()
        sender.result = CommandResultResponse(
            requestId: "req", intentId: "intent", operation: "play",
            state: "confirmed", generation: 1, transmissionPossible: true,
            deviceConfirmed: true, durable: false, effect: "playing",
            reason: nil, startedAt: 1.0, finishedAt: 1.1,
            observationRestored: true, restoreError: nil,
            nowPlaying: nowPlaying(),
        )
        let outcome = await coordinator(sender).submit(
            .play, requestID: "req",
        )
        guard case .uncertain = outcome else {
            return XCTFail("expected uncertain, got \(outcome)")
        }
    }
}
