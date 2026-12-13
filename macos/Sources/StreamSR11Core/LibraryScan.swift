import Foundation

/// SR11s heard announcing themselves on this Mac's networks.
public struct SR11Search: Codable, Equatable, Sendable {
    public let addresses: [String]
    /// Why listening was not possible, if it was not.
    public let problem: String?
}

/// What the helper reports about scanning the SR11's music list.
public struct LibraryScanStatus: Codable, Equatable, Sendable {
    public enum State: String, Codable, Sendable {
        case idle, running, finished, cancelled, failed
    }

    /// What the SR11 was read for.
    public enum Work: String, Codable, Sendable {
        case scan, address
    }

    public struct RepeatedName: Codable, Equatable, Sendable {
        public let kind: String
        public let name: String
    }

    public struct Counts: Codable, Equatable, Sendable {
        public let tracks: Int
        public let albums: Int
        public let artists: Int
        public let genres: Int
    }

    public let state: State
    public let task: Work?
    public let host: String?
    public let phase: String?
    public let fraction: Double?
    public let secondsRemaining: Int?
    public let songs: Int?
    public let cancelling: Bool?
    public let code: String?
    public let message: String?
    public let detail: String?
    public let unchanged: Bool?
    public let counts: Counts?
    public let repeatedNames: [RepeatedName]?

    public var isRunning: Bool { state == .running }

    /// What is happening now, in a few words.
    public var activity: String {
        if cancelling == true { return "Stopping…" }
        switch phase {
        case "reconnecting": return "Reconnecting to restart the scan…"
        case "songs":
            if let songs { return "Reading \(Self.number(songs)) songs…" }
            return "Reading songs…"
        case "albums": return "Reading albums…"
        case "artists": return "Reading artists…"
        case "genres": return "Reading genres…"
        case "saving": return "Saving your library…"
        default: return "Connecting to your SR11…"
        }
    }

    /// A rough time left. Rounded up, so it never promises too little.
    public var timeLeft: String? {
        guard cancelling != true, let secondsRemaining else { return nil }
        if secondsRemaining < 50 { return "Less than a minute left" }
        let minutes = Int((Double(secondsRemaining) / 60).rounded(.up))
        return minutes == 1 ? "About a minute left" : "About \(minutes) minutes left"
    }

    /// One line about a finished scan.
    public var summary: String? {
        guard state == .finished, let counts else { return nil }
        let size = "\(Self.number(counts.tracks)) songs and \(Self.number(counts.albums)) albums"
        return unchanged == true
            ? "Your library is already up to date, with \(size)."
            : "Your library is ready, with \(size)."
    }

    /// Explains names the SR11 lists more than once.
    public var repeatedNamesNote: String? {
        guard let repeatedNames, !repeatedNames.isEmpty else { return nil }
        let shown = repeatedNames.prefix(3).map { "“\($0.name)”" }
            .joined(separator: ", ")
        let more = repeatedNames.count > 3
            ? " and \(repeatedNames.count - 3) more" : ""
        return "Your SR11 lists these names more than once: \(shown)\(more). "
            + "Their songs are shown together, because it cannot tell them apart."
    }

    private static func number(_ value: Int) -> String {
        value.formatted(.number)
    }
}
