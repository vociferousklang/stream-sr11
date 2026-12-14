import Foundation

/// A DLNA music server on the home network.
public struct DlnaServer: Decodable, Equatable, Hashable, Identifiable, Sendable {
    public let id: String
    public let name: String
    public let model: String?

    public init(id: String, name: String, model: String?) {
        self.id = id
        self.name = name
        self.model = model
    }
}

public struct DlnaSearchResponse: Decodable, Equatable, Sendable {
    public let servers: [DlnaServer]
    public let problem: String?
}

/// A list inside a server: an album, an artist or whatever else it offers.
public struct DlnaFolder: Decodable, Equatable, Identifiable, Sendable {
    public enum Kind: String, Sendable {
        case album, artist, genre, playlist, folder
    }

    /// Servers may repeat their own IDs; the place in the list is unique.
    public let position: Int
    public let objectID: String
    public let title: String
    public let artist: String?
    public let childCount: Int?
    public let art: String?
    private let kindName: String

    public var id: Int { position }
    public var kind: Kind { Kind(rawValue: kindName) ?? .folder }

    enum CodingKeys: String, CodingKey {
        case position, title, artist, childCount, art
        case objectID = "id"
        case kindName = "kind"
    }

    public var subtitle: String? {
        if kind == .album, let artist { return artist }
        guard let childCount, childCount > 0 else { return nil }
        if kind == .album || kind == .playlist {
            return "\(StreamSR11Format.count(childCount)) \(childCount == 1 ? "song" : "songs")"
        }
        return "\(StreamSR11Format.count(childCount)) \(childCount == 1 ? "item" : "items")"
    }
}

public struct DlnaSong: Decodable, Equatable, Identifiable, Sendable {
    public let position: Int
    public let objectID: String
    public let title: String
    public let artist: String?
    public let album: String?
    public let trackNumber: Int?
    public let durationMs: Int?
    public let sampleRateHz: Int?
    public let bitDepth: Int?
    public let format: String?
    public let art: String?
    /// For a song in the queue: the server and the list it was played from.
    public let server: String?
    public let list: String?

    public var id: Int { position }

    enum CodingKeys: String, CodingKey {
        case position, title, artist, album, trackNumber, durationMs
        case sampleRateHz, bitDepth, format, art, server, list
        case objectID = "id"
    }

    /// Such as "FLAC · 24-bit / 96 kHz", from what the server says.
    public var quality: String? {
        let resolution = [StreamSR11Format.bitDepth(bitDepth),
                          StreamSR11Format.sampleRate(sampleRateHz)]
            .compactMap { $0 }.joined(separator: " / ")
        let text = [Self.formatName(format) ?? "", resolution]
            .filter { !$0.isEmpty }.joined(separator: " · ")
        return text.isEmpty ? nil : text
    }

    static func formatName(_ mime: String?) -> String? {
        guard let mime, let type = mime.split(separator: "/").last?
            .split(separator: ";").first else { return nil }
        switch type.trimmingCharacters(in: .whitespaces) {
        case "flac", "x-flac": return "FLAC"
        case "mpeg", "mp3", "x-mp3", "x-mpeg": return "MP3"
        case "wav", "x-wav", "wave": return "WAV"
        case "aiff", "x-aiff": return "AIFF"
        case "mp4", "m4a", "x-m4a", "aac", "x-aac": return "AAC/ALAC"
        case "ogg", "x-ogg": return "OGG"
        case "x-dsf", "dsf", "x-dff", "dff", "x-dsd", "dsd": return "DSD"
        case "x-ms-wma": return "WMA"
        case "x-ape", "ape", "x-monkeys-audio": return "APE"
        case "l16", "l24": return "PCM"
        default: return nil
        }
    }
}

public struct DlnaPage: Decodable, Equatable, Sendable {
    public let folders: [DlnaFolder]
    public let songs: [DlnaSong]
    /// Photos, videos and other things this app does not show.
    public let otherCount: Int
    public let total: Int?
    /// Where the next page starts; nil at the end.
    public let nextOffset: Int?
}

/// One list, read page by page.
public struct DlnaListing: Equatable, Sendable {
    public private(set) var folders: [DlnaFolder] = []
    public private(set) var songs: [DlnaSong] = []
    public private(set) var otherCount = 0
    public private(set) var nextOffset: Int? = 0

    public init() {}

    public var isEmpty: Bool { folders.isEmpty && songs.isEmpty }
    public var isStarted: Bool { nextOffset != 0 }

    public mutating func add(_ page: DlnaPage) {
        folders += page.folders
        songs += page.songs
        otherCount += page.otherCount
        // A server that repeats itself must not keep the app reading forever.
        let next = page.nextOffset ?? -1
        nextOffset = next > (nextOffset ?? 0) ? next : nil
    }

    /// Albums look best as covers; anything else reads best as a list.
    public var showsCovers: Bool {
        !folders.isEmpty && folders.allSatisfy { $0.kind == .album }
    }
}

/// A list that has been opened: which server, and where in it.
public struct DlnaPlace: Hashable, Sendable {
    public let server: DlnaServer
    public let objectID: String
    public let title: String
    public let subtitle: String?
    public let art: String?
    public let isAlbum: Bool

    /// The server's first list.
    public init(server: DlnaServer) {
        self.server = server
        objectID = "0"
        title = server.name
        subtitle = nil
        art = nil
        isAlbum = false
    }

    public init(server: DlnaServer, objectID: String, title: String,
                subtitle: String?, art: String?, isAlbum: Bool) {
        self.server = server
        self.objectID = objectID
        self.title = title
        self.subtitle = subtitle
        self.art = art
        self.isAlbum = isAlbum
    }

    public init(server: DlnaServer, folder: DlnaFolder) {
        self.server = server
        objectID = folder.objectID
        title = folder.title
        subtitle = folder.kind == .album ? folder.artist : nil
        art = folder.art
        isAlbum = folder.kind == .album
    }
}

// --- playing ---------------------------------------------------------------

/// One place in the queue. The same song can be in it twice.
public struct DlnaQueueEntry: Decodable, Equatable, Identifiable, Sendable {
    public let entry: Int
    public let song: DlnaSong

    public var id: Int { entry }
}

public struct DlnaQueue: Decodable, Equatable, Sendable {
    public let revision: Int
    public let entries: [DlnaQueueEntry]
}

public struct DlnaPlayerStatus: Decodable, Equatable, Sendable {
    public enum State: String, Sendable {
        case starting, playing, paused, stopped, lost
    }

    public let positionMs: Int
    public let durationMs: Int?
    public let problem: String?
    public let current: DlnaQueueEntry?
    public let index: Int?
    public let count: Int
    public let queueRevision: Int
    private let stateName: String

    public var state: State { State(rawValue: stateName) ?? .stopped }

    enum CodingKeys: String, CodingKey {
        case positionMs, durationMs, problem, current, index, count, queueRevision
        case stateName = "state"
    }

    public var isRunning: Bool { state == .starting || state == .playing }
    public var canSeek: Bool {
        (state == .playing || state == .paused) && (durationMs ?? 0) > 1000
    }
    public var hasNext: Bool { (index ?? 0) + 1 < count }

    public var label: String {
        switch state {
        case .starting: return "Starting…"
        case .playing: return "Playing from DLNA"
        case .paused: return "Paused"
        case .stopped: return "Stopped"
        case .lost: return "SR11 not answering"
        }
    }
}

public enum DlnaCommand: Equatable, Sendable {
    /// Replace the queue by this list's songs, from one of them on.
    case play(DlnaPlace, position: Int?)
    /// One song, or without a position the whole list.
    case add(DlnaPlace, position: Int?, upcoming: Bool)
    /// A list from a song found by the server's id for it, which still
    /// works when the list has changed since: for favourites.
    case playSong(DlnaFavourite)
    case addSong(DlnaFavourite, upcoming: Bool)
    case pause, resume, next, previous, clear
    case seek(Int)
    case jump(Int)
    case remove(Int)

    var name: String {
        switch self {
        case .play, .playSong: return "play"
        case .add, .addSong: return "add"
        case .pause: return "pause"
        case .resume: return "resume"
        case .next: return "next"
        case .previous: return "previous"
        case .clear: return "clear"
        case .seek: return "seek"
        case .jump: return "jump"
        case .remove: return "remove"
        }
    }

    var body: [String: Any] {
        switch self {
        case .play(let place, let position):
            return Self.list(place, position)
        case .add(let place, let position, let upcoming):
            return Self.list(place, position).merging(["upcoming": upcoming]) { $1 }
        case .playSong(let song):
            return ["server": song.server, "id": song.list, "song": song.objectID]
        case .addSong(let song, let upcoming):
            return ["server": song.server, "id": song.list, "song": song.objectID,
                    "upcoming": upcoming]
        case .pause, .resume, .next, .previous, .clear:
            return [:]
        case .seek(let position):
            return ["position_ms": position]
        case .jump(let entry), .remove(let entry):
            return ["entry": entry]
        }
    }

    private static func list(_ place: DlnaPlace, _ position: Int?) -> [String: Any] {
        var body: [String: Any] = ["server": place.server.id, "id": place.objectID]
        if let position { body["position"] = position }
        return body
    }
}

// --- favourites --------------------------------------------------------------

/// A song or album on a DLNA server, kept as a favourite on this Mac.
///
/// It is known by the server's own id, never matched to a song on the SR11's
/// drive. Servers can list one song in several places under different ids,
/// so the names are kept too.
public struct DlnaFavourite: Codable, Equatable, Hashable, Identifiable, Sendable {
    public enum Kind: String, Codable, Sendable {
        case album, track
    }

    public let kind: Kind
    public let server: String
    public let objectID: String
    /// The list a song is played from; for an album, the album.
    public let list: String
    public let serverName: String
    public let title: String
    public let artist: String?
    public let album: String?
    public let durationMs: Int?
    public let createdAt: String?

    public var id: String { "\(kind.rawValue)\u{1F}\(server)\u{1F}\(objectID)" }

    enum CodingKeys: String, CodingKey {
        case kind, server, list, serverName, title, artist, album, durationMs, createdAt
        case objectID = "id"
    }

    public init(kind: Kind, server: String, objectID: String, list: String,
                serverName: String, title: String, artist: String?,
                album: String?, durationMs: Int?, createdAt: String? = nil) {
        self.kind = kind
        self.server = server
        self.objectID = objectID
        self.list = list
        self.serverName = serverName
        self.title = title
        self.artist = Self.text(artist)
        self.album = Self.text(album)
        self.durationMs = durationMs
        self.createdAt = createdAt
    }

    /// A song as shown in an open list.
    public init(song: DlnaSong, in place: DlnaPlace) {
        self.init(kind: .track, server: place.server.id, objectID: song.objectID,
                  list: song.list ?? place.objectID, serverName: place.server.name,
                  title: song.title, artist: song.artist, album: song.album,
                  durationMs: song.durationMs)
    }

    /// A song in the queue, which knows where it came from.
    public init?(song: DlnaSong, serverName: String) {
        guard let server = song.server, let list = song.list else { return nil }
        self.init(kind: .track, server: server, objectID: song.objectID,
                  list: list, serverName: serverName, title: song.title,
                  artist: song.artist, album: song.album,
                  durationMs: song.durationMs)
    }

    /// An open album.
    public init?(album place: DlnaPlace) {
        guard place.isAlbum else { return nil }
        self.init(kind: .album, server: place.server.id, objectID: place.objectID,
                  list: place.objectID, serverName: place.server.name,
                  title: place.title, artist: place.subtitle, album: nil,
                  durationMs: nil)
    }

    /// Where it is played from or opened.
    public var place: DlnaPlace {
        DlnaPlace(server: DlnaServer(id: server, name: serverName, model: nil),
                  objectID: list, title: kind == .album ? title : (album ?? title),
                  subtitle: kind == .album ? artist : nil, art: nil,
                  isAlbum: kind == .album)
    }

    /// The same song or album, maybe listed elsewhere on the same server.
    public func isSame(as other: DlnaFavourite) -> Bool {
        guard kind == other.kind, server == other.server else { return false }
        if objectID == other.objectID { return true }
        return Self.fold(title) == Self.fold(other.title)
            && Self.fold(artist) == Self.fold(other.artist)
            && (kind == .album || Self.fold(album) == Self.fold(other.album))
    }

    var body: [String: Any] {
        var body: [String: Any] = [
            "kind": kind.rawValue, "server": server, "id": objectID,
            "list": list, "server_name": serverName, "title": title,
        ]
        if let artist { body["artist"] = artist }
        if let album { body["album"] = album }
        if let durationMs { body["duration_ms"] = durationMs }
        return body
    }

    private static func text(_ value: String?) -> String? {
        guard let value, !value.isEmpty else { return nil }
        return value
    }

    private static func fold(_ value: String?) -> String {
        (value ?? "").precomposedStringWithCanonicalMapping
            .lowercased().trimmingCharacters(in: .whitespacesAndNewlines)
    }
}

public struct DlnaFavourites: Codable, Equatable, Sendable {
    public let albums: [DlnaFavourite]
    public let tracks: [DlnaFavourite]

    public static let none = DlnaFavourites(albums: [], tracks: [])

    public init(albums: [DlnaFavourite], tracks: [DlnaFavourite]) {
        self.albums = albums
        self.tracks = tracks
    }

    public var isEmpty: Bool { albums.isEmpty && tracks.isEmpty }

    /// Every saved entry for this song or album.
    public func matches(_ item: DlnaFavourite) -> [DlnaFavourite] {
        (item.kind == .album ? albums : tracks).filter { $0.isSame(as: item) }
    }
}

/// Session-only references to covers encountered during browsing. No URLs or
/// server requests are needed when displaying a saved favourite.
public final class DlnaCoverIndex {
    private let keys = NSCache<NSString, NSString>()

    public init() { keys.countLimit = 4096 }

    private func id(_ server: String, _ kind: DlnaFavourite.Kind,
                    _ objectID: String, _ title: String) -> NSString {
        "\(server)\u{1F}\(kind.rawValue)\u{1F}\(objectID)\u{1F}\(title)" as NSString
    }

    public func key(for item: DlnaFavourite) -> String? {
        keys.object(forKey: id(item.server, item.kind, item.objectID, item.title)) as String?
    }

    public func remember(_ page: DlnaPage, in place: DlnaPlace) {
        let server = place.server.id
        for folder in page.folders where folder.kind == .album {
            if let art = folder.art {
                keys.setObject(art as NSString, forKey: id(server, .album, folder.objectID, folder.title))
            }
        }
        let albumKey = id(server, .album, place.objectID, place.title)
        let albumArt = place.isAlbum ? place.art ?? (keys.object(forKey: albumKey) as String?)
            ?? page.songs.compactMap(\.art).first : nil
        if let albumArt { keys.setObject(albumArt as NSString, forKey: albumKey) }
        for song in page.songs {
            if let art = song.art ?? albumArt {
                keys.setObject(art as NSString, forKey: id(server, .track, song.objectID, song.title))
            }
        }
    }

    public func clear() { keys.removeAllObjects() }
}
