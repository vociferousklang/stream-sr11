import Foundation

/// A saved playlist as listed in the sidebar and on the Playlists page.
public struct PlaylistSummary: Codable, Equatable, Hashable, Identifiable, Sendable {
    public let id: Int
    public let name: String
    public let count: Int
    public let createdAt: String
    public let updatedAt: String

    public init(id: Int, name: String, count: Int, createdAt: String, updatedAt: String) {
        self.id = id
        self.name = name
        self.count = count
        self.createdAt = createdAt
        self.updatedAt = updatedAt
    }

    public var countText: String {
        "\(StreamSR11Format.count(count)) \(count == 1 ? "song" : "songs")"
    }
}

public struct PlaylistsResponse: Codable, Equatable, Sendable {
    public let playlists: [PlaylistSummary]
}

/// One song in a playlist. The same song can be in it twice.
public struct PlaylistSong: Codable, Equatable, Identifiable, Sendable {
    public let entry: Int
    public let title: String
    public let artist: String?
    public let album: String?
    /// Nil when the current library does not have this song; it is kept.
    public let track: TrackSummary?

    public var id: Int { entry }
}

public struct PlaylistDetail: Codable, Equatable, Identifiable, Sendable {
    public let id: Int
    public let name: String
    public let createdAt: String
    public let updatedAt: String
    public let songs: [PlaylistSong]
    public let count: Int
    public let missingCount: Int

    public var summary: PlaylistSummary {
        PlaylistSummary(id: id, name: name, count: count,
                        createdAt: createdAt, updatedAt: updatedAt)
    }

    /// The songs that can be played, in order.
    public var playable: [TrackSummary] { songs.compactMap(\.track) }

    /// Where a song is among the playable ones; nil if it cannot be played.
    public func playableIndex(of entry: Int) -> Int? {
        var index = 0
        for song in songs {
            if song.track != nil {
                if song.entry == entry { return index }
                index += 1
            } else if song.entry == entry {
                return nil
            }
        }
        return nil
    }

    public var durationMs: Int {
        playable.compactMap(\.durationMs).reduce(0, +)
    }
}

/// What a new playlist or an Add to Playlist starts with.
public struct PlaylistAddition: Equatable, Hashable, Identifiable, Sendable {
    public let trackIDs: [Int]
    public let albumID: Int?
    /// Shown in the New Playlist sheet, such as an album's name.
    public let label: String?

    public init(trackIDs: [Int] = [], albumID: Int? = nil, label: String? = nil) {
        self.trackIDs = trackIDs
        self.albumID = albumID
        self.label = label
    }

    public var id: String { "\(trackIDs)-\(albumID ?? 0)" }
    public var isEmpty: Bool { trackIDs.isEmpty && albumID == nil }

    var body: [String: Any] {
        var body: [String: Any] = ["track_ids": trackIDs]
        if let albumID { body["album_id"] = albumID }
        return body
    }
}
