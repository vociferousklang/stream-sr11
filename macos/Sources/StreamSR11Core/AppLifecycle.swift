import Foundation

/// Serialises backend start, restart and quit operations.
///
/// All operations run on the main actor, so a simple flag is sufficient. The
/// gate is shared by restart and termination so a quit cannot overlap a
/// restart, and vice versa.
@MainActor
public final class LifecycleGate {
    public private(set) var isBusy = false

    public init() {}

    /// Returns `false` when another lifecycle operation is already running.
    public func begin() -> Bool {
        guard !isBusy else { return false }
        isBusy = true
        return true
    }

    public func end() {
        isBusy = false
    }
}

/// Coordinates asynchronous backend shutdown for application termination.
///
/// The caller defers the macOS termination reply, awaits ``requestTermination``
/// and then replies. A failed or timed-out shutdown returns ``stayOpen`` with a
/// caller-visible message instead of claiming the app can quit.
@MainActor
public final class BackendTerminationCoordinator {
    public enum Outcome: Equatable {
        case terminate
        case stayOpen(String)
    }

    private let gate: LifecycleGate
    private let stopBackend: () async -> Bool
    private let shutdownDetail: () -> String?

    public init(gate: LifecycleGate? = nil,
                stopBackend: @escaping () async -> Bool,
                shutdownDetail: @escaping () -> String? = { nil }) {
        self.gate = gate ?? LifecycleGate()
        self.stopBackend = stopBackend
        self.shutdownDetail = shutdownDetail
    }

    public func requestTermination() async -> Outcome {
        guard gate.begin() else {
            return .stayOpen(
                "A backend start or restart is already in progress. "
                + "Wait for it to finish, then quit again."
            )
        }
        defer { gate.end() }

        guard await stopBackend() else {
            let detail = shutdownDetail() ?? "The local backend did not stop."
            return .stayOpen(
                "Stream SR11 could not quit because backend shutdown did not "
                + "complete.\n\(detail)"
            )
        }
        return .terminate
    }
}
