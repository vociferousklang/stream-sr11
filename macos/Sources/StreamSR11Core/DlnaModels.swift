import Foundation

/// A DLNA music server on the home network.
public struct DlnaServer: Decodable, Equatable, Hashable, Identifiable, Sendable {
    public let id: String
    public let name: String
    public let model: String?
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

    public var id: Int { position }

    enum CodingKeys: String, CodingKey {
        case position, title, artist, album, trackNumber, durationMs
        case sampleRateHz, bitDepth, format, art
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
    case pause, resume, next, previous, clear
    case seek(Int)
    case jump(Int)
    case remove(Int)

    var name: String {
        switch self {
        case .play: return "play"
        case .add: return "add"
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
