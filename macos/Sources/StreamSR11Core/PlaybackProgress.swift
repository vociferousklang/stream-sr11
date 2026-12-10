import Combine
import Foundation

// Playback position changes every second while music plays. Publishing it
// through the app-wide model re-renders the whole window on every tick, so
// the position lives in its own small observable object and only the views
// that show it observe it.

extension NowPlayingResponse {
    /// The position to display: the device's reported progress, else the
    /// service's estimate.
    public var displayProgressMs: Int? {
        progressMs ?? estimatedProgressMs
    }

    /// The same response with the fields that change on every progress tick
    /// removed. Two polls of the same track and state compare equal, so the
    /// app-wide model publishes only real changes (track, state, connection).
    public func withoutProgress() -> NowPlayingResponse {
        NowPlayingResponse(
            trackId: trackId,
            posId: posId,
            title: title,
            artist: artist,
            album: album,
            state: state,
            progressMs: nil,
            workMode: workMode,
            trackFreshness: trackFreshness,
            stateFreshness: stateFreshness,
            progressFreshness: nil,
            progressProvisional: nil,
            connected: connected,
            generation: generation,
            disconnectedAt: disconnectedAt,
            conflictReason: conflictReason,
            estimatedProgressMs: nil,
            staleFrameCount: nil,
            durationMs: durationMs
        )
    }
}

/// The current playback position, observed only by the progress display.
@MainActor
public final class PlaybackProgress: ObservableObject {
    @Published public private(set) var progressMs: Int?
    /// Where the owner dropped the bar, shown until that seek is settled so
    /// the bar does not flick back to the old position.
    @Published public private(set) var heldMs: Int?

    public var displayMs: Int? { heldMs ?? progressMs }

    public init(progressMs: Int? = nil) {
        self.progressMs = progressMs
    }

    /// Publishes only when the position actually changed.
    @discardableResult
    public func update(_ value: Int?) -> Bool {
        guard progressMs != value else { return false }
        progressMs = value
        return true
    }

    public func hold(at milliseconds: Int) {
        if heldMs != milliseconds { heldMs = milliseconds }
    }

    public func release() {
        if heldMs != nil { heldMs = nil }
    }
}
