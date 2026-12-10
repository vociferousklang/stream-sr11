import Foundation

/// The rest of the playing album, for the Listening Room when the queue is
/// not playing. Tracks arrive in the SR11's album order;
/// this only picks the current track and the ones after it. It says nothing
/// about what the SR11 will actually play next.
public enum AlbumContext {
    public struct Item: Equatable, Sendable {
        /// 1-based position in the album.
        public let position: Int
        public let track: TrackSummary
        public let isCurrent: Bool
    }

    /// The current track and those after it; the whole album when the
    /// current track is not on it.
    public static func remaining(of tracks: [TrackSummary], currentTrackID: Int?) -> [Item] {
        let start = tracks.firstIndex { $0.id == currentTrackID } ?? 0
        return tracks.enumerated().dropFirst(start).map { index, track in
            Item(position: index + 1, track: track, isCurrent: track.id == currentTrackID)
        }
    }
}
