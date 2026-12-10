import Foundation

public enum PlaybackOperation: Sendable, Equatable {
    case play
    case pause
    case next
    case previous
    /// Absolute position, and the SR11 track it was chosen for.
    case seek(positionMs: Int, trackID: Int)
    case select(track: TrackSummary, preview: SelectionPreviewResponse)
}

public protocol PlaybackCommandSending: Sendable {
    func send(_ operation: PlaybackOperation,
              requestID: String) async throws -> CommandResultResponse
    func commandOutcome(requestID: String) async throws
        -> DurableCommandOutcomeResponse?
}

public enum PlaybackCommandOutcome: Sendable, Equatable {
    case confirmed
    case rejected(String)
    case stale(String)
    case uncertain(String)
    case failed(String)
}

/// Submits one playback write, then reconciles ambiguous outcomes by request ID.
/// It never resubmits a playback command.
public final class PlaybackCommandCoordinator: @unchecked Sendable {
    public typealias Sleeper = @Sendable (UInt64) async -> Void

    private let sender: PlaybackCommandSending
    private let sleeper: Sleeper
    private let maxAttempts: Int
    private let retryDelayNanos: UInt64

    public init(sender: PlaybackCommandSending,
                sleeper: @escaping Sleeper = { nanos in
                    try? await Task.sleep(nanoseconds: nanos)
                },
                maxAttempts: Int = 10,
                retryDelayNanos: UInt64 = 1_000_000_000) {
        self.sender = sender
        self.sleeper = sleeper
        self.maxAttempts = max(1, maxAttempts)
        self.retryDelayNanos = retryDelayNanos
    }

    public func submit(_ operation: PlaybackOperation,
                       requestID: String) async -> PlaybackCommandOutcome {
        do {
            let result = try await sender.send(operation, requestID: requestID)
            return Self.classify(result)
        } catch let error as StreamSR11APIError {
            if case .server(_, let code, let message) = error {
                if code == "uncertainty_blocked" {
                    return .uncertain(message)
                }
                if code == "stale_catalogue" || code == "stale_selection" {
                    return .stale(message)
                }
            }
            guard error.isAmbiguousAfterSubmission else {
                return .failed(error.localizedDescription)
            }
            return await reconcile(
                requestID: requestID,
                original: error.localizedDescription,
            )
        } catch {
            return await reconcile(
                requestID: requestID,
                original: error.localizedDescription,
            )
        }
    }

    private func reconcile(requestID: String,
                           original: String) async -> PlaybackCommandOutcome {
        for _ in 0..<maxAttempts {
            await sleeper(retryDelayNanos)
            do {
                if let outcome = try await sender.commandOutcome(
                    requestID: requestID,
                ) {
                    return Self.classify(outcome)
                }
            } catch {
                // Keep the bounded reconciliation window open.
            }
        }
        return .uncertain(
            "The playback outcome could not be established. Inspect the device; do not retry. (\(original))"
        )
    }

    private static func classify(_ result: CommandResultResponse)
        -> PlaybackCommandOutcome {
        if result.deviceConfirmed && result.durable == true
            && result.state == "confirmed" {
            return .confirmed
        }
        switch result.state {
        case "rejected_before_transmission", "cancelled_before_transmission":
            if !result.transmissionPossible {
                return .rejected(result.reason ?? "Rejected before transmission")
            }
            return .uncertain(result.reason ?? "The write may have been transmitted.")
        case "uncertain", "transmission_possible", "awaiting_confirmation":
            return .uncertain(result.reason ?? "The playback outcome is uncertain.")
        case "confirmed":
            return .uncertain(
                "The device confirmed but the durable state is not confirmed."
            )
        default:
            if result.transmissionPossible {
                return .uncertain(result.reason ?? "The playback outcome is uncertain.")
            }
            return .failed(result.reason ?? "Command failed with state \(result.state).")
        }
    }

    private static func classify(_ outcome: DurableCommandOutcomeResponse)
        -> PlaybackCommandOutcome {
        if outcome.pendingCommit {
            return .uncertain(
                "The durable journal has a pending commit. Inspect the device; do not retry."
            )
        }
        if outcome.deviceConfirmed && outcome.durable == true
            && outcome.state == "confirmed" {
            return .confirmed
        }
        switch outcome.state {
        case "rejected_before_transmission", "cancelled_before_transmission":
            if !outcome.transmissionPossible {
                return .rejected(outcome.reason ?? "Rejected before transmission")
            }
            return .uncertain(outcome.reason ?? "The write may have been transmitted.")
        case "uncertain", "transmission_possible", "awaiting_confirmation":
            return .uncertain(outcome.reason ?? "The playback outcome is uncertain.")
        case "confirmed":
            return .uncertain(
                "The device confirmed but the durable state is not confirmed."
            )
        default:
            if outcome.transmissionPossible {
                return .uncertain(outcome.reason ?? "The playback outcome is uncertain.")
            }
            return .failed(outcome.reason ?? "Command outcome \(outcome.state).")
        }
    }
}

extension StreamSR11APIClient: PlaybackCommandSending {
    public func send(_ operation: PlaybackOperation,
                     requestID: String) async throws -> CommandResultResponse {
        switch operation {
        case .play:
            return try await play(requestID: requestID)
        case .pause:
            return try await pause(requestID: requestID)
        case .next:
            return try await next(requestID: requestID)
        case .previous:
            return try await previous(requestID: requestID)
        case .seek(let positionMs, let trackID):
            return try await seek(
                positionMs: positionMs, trackID: trackID, requestID: requestID,
            )
        case .select(let track, let preview):
            return try await selectVerified(
                track: track, preview: preview, requestID: requestID,
            )
        }
    }
}
