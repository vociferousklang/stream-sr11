import Foundation

/// The single status chip shown beside the track in the Listening Room and
/// the mini player. Status colours are fixed (see `StatusPalette`)
/// and every status is shown with an icon and a word.
public enum ListeningStatus: Equatable, Sendable {
    /// Connected, nothing uncertain, and the track shown is the one the SR11
    /// reports.
    case confirmed
    /// A command's outcome is uncertain; controls stay disabled until the
    /// owner resolves it.
    case unconfirmed
    /// The SR11 moved on in its own order and left the queue (the queue is
    /// no longer active; see `QueueSnapshot.deviceMovedOutsideQueue`).
    case detached
    /// Not connected to the SR11.
    case offline

    /// Uncertainty outranks everything (it blocks commands), then the
    /// connection, then the queue's Detached state.
    public static func resolve(
        connected: Bool,
        uncertain: Bool,
        queueDetached: Bool,
        hasTrack: Bool
    ) -> ListeningStatus? {
        if uncertain { return .unconfirmed }
        if !connected { return .offline }
        if queueDetached { return .detached }
        return hasTrack ? .confirmed : nil
    }

    public var label: String {
        switch self {
        case .confirmed: return "Confirmed"
        case .unconfirmed: return "Unconfirmed"
        case .detached: return "Detached"
        case .offline: return "Offline"
        }
    }

    public var systemImage: String {
        switch self {
        case .confirmed: return "checkmark.circle.fill"
        case .unconfirmed: return "exclamationmark.triangle.fill"
        case .detached: return "arrow.triangle.branch"
        case .offline: return "wifi.slash"
        }
    }

    public var help: String {
        switch self {
        case .confirmed: return "The SR11 reports this track"
        case .unconfirmed: return "A command was not confirmed. Controls are paused until you resolve it."
        case .detached: return "The SR11 moved on in its own order. Press Play Queue to resume."
        case .offline: return "Not connected to the SR11"
        }
    }

    public func colour(in palette: StatusPalette) -> RGBA {
        switch self {
        case .confirmed: return palette.confirmed
        case .unconfirmed: return palette.unconfirmed
        case .detached: return palette.detached
        case .offline: return palette.offline
        }
    }
}

/// The one action a status prompt offers in the mini player and the menu
/// bar. Each maps to an existing guarded model method.
public enum ListeningPromptAction: Equatable, Sendable {
    case resolve
    case playQueue
    case connect

    public var title: String {
        switch self {
        case .resolve: return "Resolve…"
        case .playQueue: return "Play Queue"
        case .connect: return "Connect"
        }
    }
}

extension ListeningStatus {
    /// The short message under the transport. `confirmed` has none.
    public var promptMessage: String? {
        switch self {
        case .confirmed: return nil
        case .unconfirmed: return "A command wasn’t confirmed. Controls are paused until you resolve it."
        case .detached: return "The SR11 moved on in its own order. Press Play Queue to resume."
        case .offline: return "Not connected to the SR11."
        }
    }

    /// The action the prompt offers. Resolve is offered only when there is
    /// something to resolve; it never sends a playback command.
    public func promptAction(canResolve: Bool) -> ListeningPromptAction? {
        switch self {
        case .confirmed: return nil
        case .unconfirmed: return canResolve ? .resolve : nil
        case .detached: return .playQueue
        case .offline: return .connect
        }
    }
}
