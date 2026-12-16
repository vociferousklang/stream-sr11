import Foundation

public struct BackendHandshake: Codable, Sendable {
    public let status: String
    public let host: String
    public let port: Int
    public let token: String
    public let pid: Int?
    public let version: String?
    public let liveReady: Bool?
    public let hostConfigured: Bool?
}

public struct HealthResponse: Codable, Sendable {
    public let status: String
    /// True for a new user: no library has been scanned yet.
    public let libraryMissing: Bool?
    public let error: String?
    public let hostHint: String?
    public let catalogue: CatalogueHealth?
    public let artwork: ArtworkHealth?
    public let counts: LibraryCounts?
}

public struct CatalogueHealth: Codable, Sendable {
    public let available: Bool
    public let profileKey: String?
    public let generation: Int?
    public let storageOrdinal: Int?
    public let storageLabel: String?
    public let complete: Bool?
    public let isCurrent: Bool?
}

public struct ArtworkHealth: Codable, Sendable {
    public let available: Bool
    public let error: String?
}

public struct LibraryCounts: Codable, Sendable {
    public let tracks: Int
    public let albums: Int
    public let artists: Int
    public let genres: Int
}

public struct ArtworkCoverage: Codable, Sendable {
    public let available: Bool
    public let error: String?
    public let totalAlbums: Int
    public let withArtwork: Int
    public let withoutArtwork: Int
    public let ambiguousAlbums: Int
    public let coveragePercent: Double
}

public struct LibraryStats: Codable, Sendable {
    public let profileKey: String
    public let generation: Int?
    public let generationId: Int?
    public let storageOrdinal: Int?
    public let storageLabel: String?
    public let status: String?
    public let isCurrent: Bool
    public let complete: Bool
    public let trackCount: Int
    public let artistCount: Int
    public let albumCount: Int
    public let genreCount: Int
    public let ambiguousArtistNames: Int
    public let ambiguousAlbumNames: Int
    public let ambiguousGenreNames: Int
    public let reportedTotal: Int?
    public let retrievedCount: Int
    public let pages: Int
    public let fingerprint: String?
    public let startedAt: String?
    public let finishedAt: String?
    public let publishedAt: String?
    public let lastCheckedAt: String?
    public let contexts: [String]
    public let artwork: ArtworkCoverage
}

public struct ArtworkRef: Codable, Hashable, Sendable {
    public let available: Bool
    public let thumbnailUrl: String?
    public let sha256: String?
    public let width: Int?
    public let height: Int?
}

public struct AlbumSummary: Codable, Identifiable, Hashable, Sendable {
    public let id: Int
    public let name: String
    public let artist: String?
    public let trackCount: Int
    public let durationMs: Int?
    public let ambiguous: Bool
    public let artwork: ArtworkRef
    /// Broad genres for the Albums filter; nil from an older backend.
    public var genreGroups: [String]? = nil
}

public struct ArtistSummary: Codable, Identifiable, Hashable, Sendable {
    public let id: Int
    public let name: String
    public let trackCount: Int
    public let albumCount: Int
    public let ambiguous: Bool
}

public struct GenreSummary: Codable, Identifiable, Hashable, Sendable {
    public let id: Int
    public let name: String
    public let trackCount: Int
    public let albumCount: Int
    public let ambiguous: Bool
}

public struct TrackSummary: Codable, Identifiable, Hashable, Sendable {
    public let id: Int
    public let generationId: Int
    public let deviceProfileKey: String
    public let deviceTrackId: Int
    public let albumId: Int?
    public let title: String
    public let artist: String
    public let album: String?
    public let genre: String?
    public let albumArtist: String?
    public let durationMs: Int?
    public let trackNumber: Int?
    public let discNumber: Int?
    public let sampleRateHz: Int?
    public let bitDepth: Int?
    public let bitRateKbps: Int?
    public let channelCount: Int?
    public let isSacd: Bool?
    public let isCue: Bool?
    public let isDsd: Bool?
    public let fileFormat: String?
    /// Nil when the artist name is missing or ambiguous in the catalogue.
    public var artistId: Int? = nil
}

public struct AlbumDetail: Codable, Sendable {
    public let album: AlbumSummary
    public let tracks: [TrackSummary]
    public let totalDurationMs: Int?
}

public struct ArtistDetail: Codable, Sendable {
    public let artist: ArtistSummary
    public let albums: [AlbumSummary]
    public let tracks: [TrackSummary]
    public let tracksTotal: Int
}

public struct GenreDetail: Codable, Sendable {
    public let genre: GenreSummary
    public let albums: [AlbumSummary]
    public let tracks: [TrackSummary]
    public let tracksTotal: Int
}

public struct SearchResponse: Codable, Sendable {
    public let query: String
    public let albums: [AlbumSummary]
    public let artists: [ArtistSummary]
    public let genres: [GenreSummary]
    public let tracks: [TrackSummary]
    /// Full match counts; the lists above hold one page of them.
    public let totals: SearchTotals?
}

public struct SearchTotals: Codable, Equatable, Sendable {
    public let albums: Int
    public let artists: Int
    public let genres: Int
    public let tracks: Int
}

/// One group of search results.
public enum SearchGroup: String, CaseIterable, Hashable, Sendable {
    case albums, artists, genres, tracks

    public var title: String { rawValue.capitalized }
}

extension SearchResponse {
    public func total(_ group: SearchGroup) -> Int {
        switch group {
        case .albums: return totals?.albums ?? albums.count
        case .artists: return totals?.artists ?? artists.count
        case .genres: return totals?.genres ?? genres.count
        case .tracks: return totals?.tracks ?? tracks.count
        }
    }

    public func count(_ group: SearchGroup) -> Int {
        switch group {
        case .albums: return albums.count
        case .artists: return artists.count
        case .genres: return genres.count
        case .tracks: return tracks.count
        }
    }
}

public struct PageResponse<Element: Codable & Sendable>: Codable, Sendable {
    public let items: [Element]
    public let total: Int
    public let limit: Int
    public let offset: Int
}

public struct APIErrorBody: Codable, Sendable {
    public let error: String
    public let message: String
}


public struct SelectionPreviewResponse: Codable, Sendable, Equatable {
    public let deviceProfileKey: String
    public let generationId: Int
    public let title: String
    public let deviceTrackId: Int
    public let allSongsPosition: Int
    public let allSongsTotal: Int
    public let verified: Bool
}

public struct NowPlayingResponse: Codable, Sendable, Equatable {
    public let trackId: Int?
    public let posId: Int?
    public let title: String?
    public let artist: String?
    public let album: String?
    public let state: Int?
    public let progressMs: Int?
    public let workMode: String?
    public let trackFreshness: String?
    public let stateFreshness: String?
    public let progressFreshness: String?
    public let progressProvisional: Bool?
    public let connected: Bool
    public let generation: Int?
    public let disconnectedAt: Double?
    public let conflictReason: String?
    public let estimatedProgressMs: Int?
    public let staleFrameCount: Int?
    public let durationMs: Int?
}

public struct DeviceStatusResponse: Codable, Sendable, Equatable {
    public let host: String
    public let port: Int
    public let profile: String
}

public struct ServiceStatusResponse: Codable, Sendable, Equatable {
    public let state: String
    public let device: DeviceStatusResponse
    public let connected: Bool
    public let generation: Int?
    public let observationActive: Bool
    public let observationSuspended: Bool
    public let busy: Bool
    public let blockingUncertainty: Bool
    public let pendingCommit: Bool
    public let journalRevision: Int?
    public let lastError: String?
    public let journalAvailable: Bool?
}

public struct EnrichmentScore: Codable, Sendable, Equatable {
    public let total: Double
    public let title: Double
    public let artist: Double
    public let trackCount: Double
    public let trackTitles: Double
    public let durations: Double
    public let year: Double?
    public let reasons: [String]
    public let warnings: [String]
}

public struct EnrichmentCandidate: Codable, Sendable, Equatable, Identifiable {
    public let provider: String
    public let matchType: String
    public let mbid: String
    public let releaseGroupId: String?
    public let title: String
    public let artist: String?
    public let year: Int?
    public let releaseType: String?
    public let country: String?
    public let label: String?
    public let trackCount: Int?
    public let sourceUrl: String?
    public let score: EnrichmentScore

    public var id: String { "\(provider):\(matchType):\(mbid)" }

    /// Small Cover Art Archive preview (250 px) for choosing between
    /// candidates.  It is only displayed, never saved.
    public var coverPreviewURL: URL? {
        let kind = matchType == "release_group" ? "release-group" : "release"
        return URL(string: "https://coverartarchive.org/\(kind)/\(mbid)/front-250")
    }
}

public struct EnrichmentMatch: Codable, Sendable, Equatable {
    public let albumId: Int
    public let albumName: String
    public let decision: String
    public let confidence: Double
    public let reasons: [String]
    public let warnings: [String]
    public let best: EnrichmentCandidate?
    public let alternatives: [EnrichmentCandidate]
}

public struct EnrichmentResult: Codable, Sendable, Equatable {
    public let albumId: Int
    public let albumName: String
    public let status: String
    public let confidence: Double
    public let matchType: String?
    public let mbid: String?
    public let artworkImported: Bool
    public let message: String?
    public let match: EnrichmentMatch?
}

public struct EnrichmentProgress: Codable, Sendable, Equatable {
    public let total: Int
    public let processed: Int
    public let found: Int
    public let ambiguous: Int
    public let unavailable: Int
    public let failed: Int
    public let skipped: Int
    public let currentAlbumId: Int?
    public let currentAlbumName: String?
    public let cancelled: Bool
    public let finished: Bool
    public let message: String?
    public let paused: Bool?
    public let provider: String?
    public let providerStatus: String?
    public let failureKind: String?
    public let resumeInSeconds: Double?
}

public struct EnrichmentJob: Codable, Sendable, Equatable {
    public let jobId: String
    public let status: String
    public let progress: EnrichmentProgress
    public let results: [EnrichmentResult]
    public let error: String?
    public let startedAt: Double
    public let finishedAt: Double?
}

/// Per-album lookup state used to offer remove / reject / don't look up.
public struct AlbumLookupInfo: Codable, Sendable, Equatable {
    public let albumId: Int
    public let albumName: String
    public let artworkAvailable: Bool
    public let artworkSource: String?
    public let artworkFromMusicbrainz: Bool
    /// A cover Stream SR11 found online.
    public let artworkOnline: Bool?

    public var coverFoundOnline: Bool { artworkOnline ?? artworkFromMusicbrainz }
    public let musicbrainzReleaseId: String?
    public let musicbrainzReleaseGroupId: String?
    public let skipLookup: Bool
    public let lastOutcome: String?
    public let lastAttemptAt: String?
    public let rejectedCount: Int
    public let searchTitle: String
    public let searchArtist: String?
}

public struct RemoveArtworkResponse: Codable, Sendable, Equatable {
    public let albumId: Int
    public let removed: Bool
    public let rejectedIds: Int
    public let lookup: AlbumLookupInfo
}

public struct MissingArtworkResponse: Codable, Sendable {
    public let items: [AlbumSummary]
}

public struct QueueEntry: Codable, Identifiable, Hashable, Sendable {
    public let entryId: String
    public let deviceTrackId: Int
    public let title: String
    public let artist: String
    public let album: String?
    public let albumId: Int?
    public let durationMs: Int?
    public let trackNumber: Int?
    public let discNumber: Int?
    public let allSongsPosition: Int
    public let allSongsTotal: Int
    public let generationId: Int?
    public let profileKey: String?
    public let stale: Bool

    public var id: String { entryId }
}

public struct QueueSnapshot: Codable, Sendable, Equatable {
    public let entries: [QueueEntry]
    public let order: [String]
    public let currentEntryId: String?
    public let current: QueueEntry?
    public let requestedEntryId: String?
    public let requested: QueueEntry?
    public let active: Bool
    public let shuffle: Bool
    public let repeatMode: String
    public let mode: String
    public let generationId: Int?
    public let profileKey: String?
    public let completed: Bool
    public let detached: Bool
    /// Why the queue detached: "device_moved", "owner_selection" or
    /// "removed_current". Nil while attached, and from older backends.
    public let detachReason: String?
    public let uncertain: Bool
    public let message: String?
    public let lastDeviceTrackId: Int?
    public let lastDeviceState: Int?
    public let lastRequestId: String?
    public let lastOutcome: String?
    public let staleEntries: Int
    /// Names this content, to ask for the queue only when it has changed.
    public let tag: String

    /// The entries after the current one, or after the requested one before
    /// anything plays; the whole queue when there is neither.
    public var upcoming: [QueueEntry] {
        guard let anchor = currentEntryId ?? requestedEntryId,
              let index = order.firstIndex(of: anchor) else { return entries }
        let known = Dictionary(entries.map { ($0.entryId, $0) }) { first, _ in first }
        return order[(index + 1)...].compactMap { known[$0] }
    }

    enum CodingKeys: String, CodingKey {
        case entries, order, currentEntryId, current, requestedEntryId
        case requested, active, shuffle
        case repeatMode = "repeat"
        case mode, generationId, profileKey, completed, detached, detachReason
        case uncertain, message, lastDeviceTrackId, lastDeviceState, lastRequestId
        case lastOutcome, staleEntries, tag
    }
}

/// The answer to a repeated question for the queue: nothing new, or all of it.
enum QueuePoll: Decodable {
    case unchanged
    case changed(QueueSnapshot)

    private enum CodingKeys: String, CodingKey { case unchanged }

    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        if try container.decodeIfPresent(Bool.self, forKey: .unchanged) == true {
            self = .unchanged
        } else {
            self = .changed(try QueueSnapshot(from: decoder))
        }
    }
}

public struct StorageReadinessResponse: Codable, Sendable, Equatable {
    public let ready: Bool
    public let readinessPath: String?
    public let totalSeconds: Double?
    public let settingsSkipped: Bool?
    public let settingsSeconds: Double?
    public let checksAfterSettings: Int?
    public let observationRestored: Bool?
    public let restoreError: String?
}

public struct CapabilityResponse: Codable, Sendable {
    public let name: String
    public let level: String
    public let note: String
}

public struct CapabilitiesResponse: Codable, Sendable {
    public let sharedSession: Bool
    public let oneShotFallback: Bool
    public let operations: [CapabilityResponse]
    public let library: CapabilityResponse
    public let events: Bool
}

public struct CommandSummaryResponse: Codable, Sendable, Equatable {
    public let intentId: String
    public let requestId: String?
    public let state: String
    public let description: String
    public let attemptCount: Int
    public let durable: Bool?
    public let generation: Int?
    public let failureReason: String?
}

public struct UncertaintyResponse: Codable, Sendable, Equatable {
    public let available: Bool
    public let revision: Int?
    public let pendingCommit: Bool
    public let blocking: [CommandSummaryResponse]
    public let error: String?
    /// The resolved outcome whose durable commit was interrupted, if any.
    public let pending: CommandSummaryResponse?
}

public struct CommandResultResponse: Codable, Sendable {
    public let requestId: String
    public let intentId: String
    public let operation: String
    public let state: String
    public let generation: Int?
    public let transmissionPossible: Bool
    public let deviceConfirmed: Bool
    public let durable: Bool?
    public let effect: String?
    public let reason: String?
    public let startedAt: Double
    public let finishedAt: Double?
    public let observationRestored: Bool
    public let restoreError: String?
    public let nowPlaying: NowPlayingResponse
}


public struct DurableCommandOutcomeResponse: Codable, Sendable, Equatable {
    public let requestId: String
    public let intentId: String
    public let description: String
    public let state: String
    public let generation: Int?
    public let transmissionPossible: Bool
    public let deviceConfirmed: Bool
    public let durable: Bool?
    public let reason: String?
    public let createdAt: Double?
    public let finishedAt: Double?
    public let journalRevision: Int?
    public let pendingCommit: Bool
}

public enum SelectionValidation {
    /// The displayed row must still describe the same catalogue identity.
    public static func matches(track: TrackSummary,
                               preview: SelectionPreviewResponse) -> Bool {
        track.generationId == preview.generationId
            && track.deviceProfileKey == preview.deviceProfileKey
            && track.deviceTrackId == preview.deviceTrackId
            && track.title == preview.title
    }
}
