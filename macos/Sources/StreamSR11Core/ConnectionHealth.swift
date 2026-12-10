import Foundation

/// What one status poll says about the SR11 connection.
public enum ConnectionHealth: Equatable, Sendable {
    case stopped
    case connected
    /// The service still runs, but its connection to the SR11 has ended.
    case lost
    /// Still starting or stopping: keep the state on screen.
    case unchanged

    public static let lostMessage =
        "The SR11 connection was lost. Check that the SR11 is on, then connect again."

    public static func assess(_ status: ServiceStatusResponse,
                              isConnecting: Bool) -> ConnectionHealth {
        switch status.state {
        case "stopped": return .stopped
        case "running":
            if status.connected { return .connected }
            return isConnecting ? .unchanged : .lost
        default: return .unchanged
        }
    }
}
