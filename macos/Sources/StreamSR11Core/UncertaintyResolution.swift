import Foundation

/// The owner's recorded decision after inspecting the SR11 following an
/// uncertain playback outcome. Raw values match the backend journal.
public enum UncertaintyDecision: String, CaseIterable, Sendable, Identifiable {
    case effectObserved = "effect_observed"
    case noEffectObserved = "no_effect_observed"
    case abandoned = "abandoned"

    public var id: String { rawValue }

    public var label: String {
        switch self {
        case .effectObserved:
            return "The command took effect on the SR11"
        case .noEffectObserved:
            return "The command had no effect on the SR11"
        case .abandoned:
            return "Can't tell — abandon this command"
        }
    }
}

/// Validated request to clear one blocking uncertain write.
///
/// This records a decision in the local durable journal only. It never sends,
/// repeats or replays a playback command.
public struct UncertaintyResolution: Sendable, Equatable {
    public static let maxNoteLength = 500

    public let intentID: String
    public let decision: UncertaintyDecision
    public let note: String

    public init?(intentID: String, decision: UncertaintyDecision, note: String) {
        let trimmed = note.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !intentID.isEmpty, !trimmed.isEmpty,
              trimmed.count <= Self.maxNoteLength else {
            return nil
        }
        self.intentID = intentID
        self.decision = decision
        self.note = trimmed
    }

    public var requestBody: [String: String] {
        [
            "intent_id": intentID,
            "decision": decision.rawValue,
            "note": note,
        ]
    }
}

public struct ReconciliationResultResponse: Codable, Sendable {
    public let intentId: String
    public let requestId: String?
    public let description: String
    public let decision: String
    public let note: String
    public let journalRevision: Int
    public let blockingUncertainty: Bool
    public let observationRestored: Bool
    public let reconnectRequired: Bool
    public let restoreError: String?
}

public struct PendingCommitRecoveryResponse: Codable, Sendable {
    public let intentId: String
    public let requestId: String?
    public let description: String
    public let state: String
    public let journalRevision: Int
    public let blockingUncertainty: Bool
    public let observationRestored: Bool
    public let reconnectRequired: Bool
    public let restoreError: String?
}

public struct RecoverPendingCommitResponse: Codable, Sendable {
    public let recovery: PendingCommitRecoveryResponse
    public let uncertainty: UncertaintyResponse
    public let status: ServiceStatusResponse
}

public struct ReconcileUncertaintyResponse: Codable, Sendable {
    public let reconciliation: ReconciliationResultResponse
    public let uncertainty: UncertaintyResponse
    public let status: ServiceStatusResponse
}
