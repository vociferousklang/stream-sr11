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

    func role(of entryID: String, connected: Bool = true) -> QueueEntryRole {
        guard entryID == currentEntryId else { return .other }
        return !connected || currentEntryIsHistorical || uncertain || !active ? .lastFromQueue : .playing
    }

    /// True when the SR11 changed track on its own and left the queue, so the
    /// Listening Room and mini player should show the Detached status.
    ///
    /// The backend always clears `active` when the queue detaches, so this
    /// must not depend on `active`. It is false when the owner left the
    /// queue on purpose (picked another track, paused the queue, removed the
    /// playing entry), when the queue has finished, and while uncertain.
    var deviceMovedOutsideQueue: Bool {
        detached && !completed && !uncertain && detachReason == "device_moved"
    }

    /// Caption shown above the current entry in the queue header, if any.
    var currentEntryCaption: String? {
        guard current != nil, currentEntryIsHistorical else { return nil }
        return "Last track from the queue"
    }

    func statusText(connected: Bool) -> String {
        if active && !connected && !uncertain { return "Playback status unavailable" }
        return statusText
    }

    /// One-line queue status and the action to start playback.
    var statusText: String {
        if uncertain {
            return "Check playback on the SR11"
        }
        if completed {
            return "Queue finished — device playback may continue"
        }
        if detached {
            return "Detached — press Play Queue to resume"
        }
        if !active {
            return "Inactive — press Play Queue to start"
        }
        return "Queue active"
    }

    /// Shuffle button title that states the current setting in words.
    var shuffleLabel: String {
        shuffle ? "Shuffle: On" : "Shuffle: Off"
    }
}
