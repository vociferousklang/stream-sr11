import Foundation

/// What can be a favourite.
public enum FavouriteKind: String, CaseIterable, Hashable, Sendable {
    case album, artist, track
}

/// The owner's favourites, matched to the current catalogue by the backend.
public struct FavouritesResponse: Codable, Equatable, Sendable {
    public let albums: [AlbumSummary]
    public let artists: [ArtistSummary]
    public let tracks: [TrackSummary]
    /// Every hearted id. Duplicate copies of a song share one favourite, so
    /// there can be more ids than entries in the lists above.
    public let albumIds: Set<Int>
    public let artistIds: Set<Int>
    public let trackIds: Set<Int>
    public let missing: [MissingFavourite]
    /// Songs and albums on DLNA servers, kept apart from the ones above.
    public let dlna: DlnaFavourites

    enum CodingKeys: String, CodingKey {
        case albums, artists, tracks, albumIds, artistIds, trackIds, missing, dlna
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        albums = try container.decode([AlbumSummary].self, forKey: .albums)
        artists = try container.decode([ArtistSummary].self, forKey: .artists)
        tracks = try container.decode([TrackSummary].self, forKey: .tracks)
        albumIds = try container.decode(Set<Int>.self, forKey: .albumIds)
        artistIds = try container.decode(Set<Int>.self, forKey: .artistIds)
        trackIds = try container.decode(Set<Int>.self, forKey: .trackIds)
        missing = try container.decode([MissingFavourite].self, forKey: .missing)
        // Older helpers do not know DLNA favourites.
        dlna = try container.decodeIfPresent(DlnaFavourites.self, forKey: .dlna) ?? .none
    }

    public func contains(_ kind: FavouriteKind, id: Int) -> Bool {
        switch kind {
        case .album: return albumIds.contains(id)
        case .artist: return artistIds.contains(id)
        case .track: return trackIds.contains(id)
        }
    }

    public var isEmpty: Bool {
        albums.isEmpty && artists.isEmpty && tracks.isEmpty && dlna.isEmpty
    }
}

/// A favourite that the current catalogue does not contain. It is kept.
public struct MissingFavourite: Codable, Equatable, Sendable {
    public let kind: String
    public let name: String
    public let artist: String?
    public let album: String?
}

public struct PlayHistoryResponse: Codable, Equatable, Sendable {
    public let albums: [PlayedAlbum]
    public let tracks: [PlayedTrack]
    public let total: Int
}

public struct PlayedAlbum: Codable, Equatable, Identifiable, Sendable {
    public let playedAt: String
    public let album: AlbumSummary

    public var id: Int { album.id }
}

public struct PlayedTrack: Codable, Equatable, Identifiable, Sendable {
    public let id: Int
    public let playedAt: String
    public let title: String
    public let artist: String?
    public let album: String?
    /// Nil when the current catalogue no longer has this song.
    public let track: TrackSummary?
}

public enum PlayedTime {
    /// "Just now", "12 min ago", "Today 14:05", "Yesterday 21:40" or a date.
    public static func text(_ timestamp: String, now: Date = Date(),
                            calendar: Calendar = .current,
                            locale: Locale = .current) -> String {
        guard let date = ISO8601DateFormatter().date(from: timestamp) else {
            return ""
        }
        let seconds = now.timeIntervalSince(date)
        if seconds < 60 { return "Just now" }
        if seconds < 3600 { return "\(Int(seconds / 60)) min ago" }
        let formatter = DateFormatter()
        formatter.calendar = calendar
        formatter.timeZone = calendar.timeZone
        formatter.locale = locale
        formatter.dateStyle = .none
        formatter.timeStyle = .short
        let time = formatter.string(from: date)
        if calendar.isDate(date, inSameDayAs: now) { return "Today \(time)" }
        if let yesterday = calendar.date(byAdding: .day, value: -1, to: now),
           calendar.isDate(date, inSameDayAs: yesterday) {
            return "Yesterday \(time)"
        }
        formatter.timeStyle = .none
        formatter.dateStyle = .medium
        return formatter.string(from: date)
    }
}
