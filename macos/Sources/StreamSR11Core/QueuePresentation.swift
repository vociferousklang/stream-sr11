import Foundation

/// How the queue screen should present an entry.
///
/// `currentEntryId` names the last entry the queue selected or followed. Once
/// the queue has detached (the SR11 moved to a track outside the queue) or
/// finished, that entry is no longer known to be what the device is playing,
/// so it must not be drawn as "now playing".
public enum QueueEntryRole: Equatable, Sendable {
    /// The queue owns playback and this is its current entry.
    case playing
    /// The queue's last entry, while the device plays something else or the
    /// queue has finished.
    case lastFromQueue
    case other
}

public extension QueueSnapshot {
    /// True when the current entry can no longer be presented as playing.
    var currentEntryIsHistorical: Bool {
        detached || completed
    }

    func role(of entryID: String) -> QueueEntryRole {
        guard entryID == currentEntryId else { return .other }
        return currentEntryIsHistorical ? .lastFromQueue : .playing
    }

    /// Caption shown above the current entry in the queue header, if any.
    var currentEntryCaption: String? {
        guard current != nil, currentEntryIsHistorical else { return nil }
        return "Last track from the queue"
    }

    /// One-line queue status, including the action that re-arms the queue.
    var statusText: String {
        if uncertain {
            return "Outcome uncertain — inspect the device"
        }
        if completed {
            return "Queue finished — device playback may continue"
        }
        if detached {
            return "Detached — device playback is outside the queue · press Play Queue to resume"
        }
        if !active {
            return "Inactive — press Play Queue to arm"
        }
        return "Queue owns playback"
    }

    /// Shuffle button title that states the current setting in words.
    var shuffleLabel: String {
        shuffle ? "Shuffle: On" : "Shuffle: Off"
    }
}
