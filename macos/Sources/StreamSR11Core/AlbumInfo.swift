import Foundation

/// Who did one job on an album, such as Producer or Guitar.
public struct AlbumCredit: Codable, Sendable, Equatable {
    public let role: String
    public let names: [String]
    /// How many further names were left out.
    public let more: Int

    public var namesText: String {
        let listed = names.joined(separator: ", ")
        return more > 0 ? "\(listed) and \(more) more" : listed
    }
}

public struct AlbumIntroduction: Codable, Sendable, Equatable {
    public let text: String
    public let title: String
    public let url: String
}

/// Background facts about an album from MusicBrainz and Wikipedia.
public struct AlbumInfo: Codable, Sendable, Equatable {
    public let releaseGroupId: String
    public let title: String
    public let artist: String
    /// "1988", "1988-05" or "1988-05-24".
    public let released: String?
    public let labels: [String]
    public let places: [String]
    public let crew: [AlbumCredit]
    public let musicians: [AlbumCredit]
    public let musicbrainzUrl: String
    public let introduction: AlbumIntroduction?

    /// Labelled facts above the credits; unknown ones are left out.
    public func facts(locale: Locale = .current) -> [TechnicalFact] {
        var facts: [TechnicalFact] = []
        if let released = released.flatMap({ Self.dateText($0, locale: locale) }) {
            facts.append(TechnicalFact(label: "Released", value: released))
        }
        if !labels.isEmpty {
            facts.append(TechnicalFact(label: "Label", value: labels.joined(separator: ", ")))
        }
        if !places.isEmpty {
            facts.append(TechnicalFact(label: "Recorded at", value: places.joined(separator: ", ")))
        }
        return facts
    }

    /// A date as precise as the source: "24 May 1988", "May 1988" or "1988".
    static func dateText(_ value: String, locale: Locale = .current) -> String? {
        let parts = value.split(separator: "-").map { Int($0) }
        guard (1...3).contains(parts.count), let year = parts[0], year > 0,
              !parts.contains(where: { $0 == nil }) else { return nil }
        if parts.count == 1 { return String(year) }
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = .gmt
        let components = DateComponents(
            year: year, month: parts[1], day: parts.count == 3 ? parts[2] : 1,
        )
        guard components.isValidDate(in: calendar),
              let date = calendar.date(from: components) else { return String(year) }
        var style = Date.FormatStyle(locale: locale, calendar: calendar, timeZone: .gmt)
            .month(.wide).year()
        if parts.count == 3 { style = style.day() }
        return date.formatted(style)
    }
}

/// Another album the playing one might be.
public struct AlbumInfoChoice: Codable, Sendable, Equatable, Identifiable {
    public let releaseGroupId: String
    public let title: String
    public let artist: String
    public let year: Int?

    public var id: String { releaseGroupId }

    public var detail: String {
        [artist, year.map(String.init) ?? ""].filter { !$0.isEmpty }.joined(separator: " · ")
    }
}

/// What is saved on this Mac about one album.
public struct AlbumInfoAnswer: Codable, Sendable, Equatable {
    public enum Status: String, Codable, Sendable {
        /// Never looked up.
        case none
        case found
        /// Several albums could be meant.
        case choose
        case notFound = "not_found"
    }

    public let albumId: Int
    public let status: Status
    public let info: AlbumInfo?
    public let choices: [AlbumInfoChoice]
    /// Nothing is saved yet, or it is time to try again.
    public let needsLookup: Bool
    /// The date, label and introduction are there; the next lookup adds the
    /// musicians and crew.
    public let creditsPending: Bool
}

extension QueueSnapshot {
    /// The album the queue plays after the current one, to look up in
    /// advance. Nothing while the queue isn't playing: the SR11 then picks
    /// what comes next.
    public func nextAlbumID(after current: Int) -> Int? {
        guard active else { return nil }
        return upcoming.lazy.filter { !$0.stale }.compactMap(\.albumId).first { $0 != current }
    }
}

/// How the Listening Room shares its space between Up Next and album info.
public enum ListeningRoomLayout {
    /// Below this width the two take turns in one place.
    public static let sideBySideWidth: Double = 700
    /// From this width the panel puts crew and musicians next to each other.
    public static let twoColumnWidth: Double = 560

    public static func showsSideBySide(width: Double) -> Bool {
        width >= sideBySideWidth
    }
}
