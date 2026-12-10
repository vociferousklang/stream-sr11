import Foundation

public enum AlbumSort: String, CaseIterable, Identifiable, Sendable {
    case name, artist

    public var id: String { rawValue }

    public var title: String {
        switch self {
        case .name: return "Album Name"
        case .artist: return "Artist"
        }
    }
}

public struct GenreChoice: Equatable, Identifiable, Sendable {
    public let name: String
    public let albumCount: Int

    public var id: String { name }
}

/// Genre filter and sorting of the Albums page.
public enum AlbumBrowsing {
    static let unknown = "Unknown"

    /// Genre groups in use, by name, with "Unknown" last.
    public static func genres(in albums: [AlbumSummary]) -> [GenreChoice] {
        var counts: [String: Int] = [:]
        for album in albums {
            for group in album.genreGroups ?? [] { counts[group, default: 0] += 1 }
        }
        return counts.map { GenreChoice(name: $0.key, albumCount: $0.value) }
            .sorted {
                if ($0.name == unknown) != ($1.name == unknown) {
                    return $1.name == unknown
                }
                return $0.name.localizedStandardCompare($1.name) == .orderedAscending
            }
    }

    /// `genre` nil shows every album. Sorting by name keeps the given order,
    /// which is how the backend lists albums.
    public static func arrange(_ albums: [AlbumSummary], genre: String?,
                               sort: AlbumSort) -> [AlbumSummary] {
        let shown = genre.map { wanted in
            albums.filter { $0.genreGroups?.contains(wanted) == true }
        } ?? albums
        guard sort == .artist else { return shown }
        return shown.enumerated()
            .map { (key: artistKey($0.element), index: $0.offset, album: $0.element) }
            .sorted {
                if $0.key.isEmpty != $1.key.isEmpty { return $1.key.isEmpty }
                let order = $0.key.localizedStandardCompare($1.key)
                return order == .orderedSame
                    ? $0.index < $1.index : order == .orderedAscending
            }
            .map(\.album)
    }

    /// "The Beatles" sorts under B.
    private static func artistKey(_ album: AlbumSummary) -> String {
        let artist = (album.artist ?? "").trimmingCharacters(in: .whitespaces)
        return artist.lowercased().hasPrefix("the ")
            ? String(artist.dropFirst(4)) : artist
    }
}
