import Foundation

public enum StreamSR11APIError: Error, LocalizedError {
    case invalidURL
    case transport(String)
    case server(status: Int, code: String, message: String)
    case decoding(String)

    public var errorDescription: String? {
        switch self {
        case .invalidURL:
            return "The backend URL is invalid."
        case .transport(let message):
            return message
        case .server(_, _, let message):
            return message
        case .decoding(let message):
            return "The backend response could not be read: \(message)"
        }
    }

    /// True when a playback write may already have been transmitted even
    /// though the client did not receive a definitive result.
    public var isAmbiguousAfterSubmission: Bool {
        switch self {
        case .invalidURL:
            return false
        case .transport, .decoding:
            return true
        case .server(let status, let code, _):
            if status >= 500 {
                return !["service_not_running", "service_unavailable"].contains(code)
            }
            if status == 408 {
                return true
            }
            if status == 409 {
                return ["duplicate_request", "operation_exists"].contains(code)
            }
            return false
        }
    }
}

public final class StreamSR11APIClient: @unchecked Sendable {
    public let baseURL: URL
    private let token: String
    private let session: URLSession
    private let decoder: JSONDecoder

    public init(baseURL: URL, token: String) {
        self.baseURL = baseURL
        self.token = token
        let configuration = URLSessionConfiguration.ephemeral
        configuration.timeoutIntervalForRequest = 15
        // Selection allows 300 s and the cold-start listing deadline is 240 s.
        configuration.timeoutIntervalForResource = 360
        configuration.requestCachePolicy = .reloadIgnoringLocalCacheData
        self.session = URLSession(configuration: configuration)
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        self.decoder = decoder
    }

    public func health() async throws -> HealthResponse {
        try await get("/v1/local/health")
    }

    public func stats() async throws -> LibraryStats {
        try await get("/v1/local/stats")
    }

    public func albums(limit: Int = 500, offset: Int = 0,
                       sort: String = "name", search: String? = nil)
        async throws -> PageResponse<AlbumSummary> {
        var query = [
            URLQueryItem(name: "limit", value: String(limit)),
            URLQueryItem(name: "offset", value: String(offset)),
            URLQueryItem(name: "sort", value: sort),
        ]
        if let search, !search.isEmpty {
            query.append(URLQueryItem(name: "q", value: search))
        }
        return try await get("/v1/local/albums", query: query)
    }

    public func album(id: Int) async throws -> AlbumDetail {
        try await get("/v1/local/albums/\(id)")
    }

    public func artists(limit: Int = 500, offset: Int = 0,
                        sort: String = "name", search: String? = nil)
        async throws -> PageResponse<ArtistSummary> {
        var query = [
            URLQueryItem(name: "limit", value: String(limit)),
            URLQueryItem(name: "offset", value: String(offset)),
            URLQueryItem(name: "sort", value: sort),
        ]
        if let search, !search.isEmpty {
            query.append(URLQueryItem(name: "q", value: search))
        }
        return try await get("/v1/local/artists", query: query)
    }

    public func artist(id: Int) async throws -> ArtistDetail {
        try await get("/v1/local/artists/\(id)")
    }

    public func genres(limit: Int = 500, offset: Int = 0,
                       sort: String = "name", search: String? = nil)
        async throws -> PageResponse<GenreSummary> {
        var query = [
            URLQueryItem(name: "limit", value: String(limit)),
            URLQueryItem(name: "offset", value: String(offset)),
            URLQueryItem(name: "sort", value: sort),
        ]
        if let search, !search.isEmpty {
            query.append(URLQueryItem(name: "q", value: search))
        }
        return try await get("/v1/local/genres", query: query)
    }

    public func genre(id: Int) async throws -> GenreDetail {
        try await get("/v1/local/genres/\(id)")
    }

    public func tracks(limit: Int = 500, offset: Int = 0,
                       sort: String = "title", search: String? = nil,
                       albumID: Int? = nil, artistID: Int? = nil,
                       genreID: Int? = nil)
        async throws -> PageResponse<TrackSummary> {
        var query = [
            URLQueryItem(name: "limit", value: String(limit)),
            URLQueryItem(name: "offset", value: String(offset)),
            URLQueryItem(name: "sort", value: sort),
        ]
        if let search, !search.isEmpty {
            query.append(URLQueryItem(name: "q", value: search))
        }
        if let albumID {
            query.append(URLQueryItem(name: "album_id", value: String(albumID)))
        }
        if let artistID {
            query.append(URLQueryItem(name: "artist_id", value: String(artistID)))
        }
        if let genreID {
            query.append(URLQueryItem(name: "genre_id", value: String(genreID)))
        }
        return try await get("/v1/local/tracks", query: query)
    }

    /// `group` limits the search to one kind of result, for "Show all".
    public func search(_ text: String, limit: Int = 20, offset: Int = 0,
                       group: SearchGroup? = nil) async throws
        -> SearchResponse {
        try await get("/v1/local/search", query: [
            URLQueryItem(name: "q", value: text),
            URLQueryItem(name: "limit", value: String(limit)),
            URLQueryItem(name: "offset", value: String(offset)),
            URLQueryItem(name: "scope", value: group?.rawValue ?? "all"),
        ])
    }

    public func favourites() async throws -> FavouritesResponse {
        try await get("/v1/local/user/favourites")
    }

    /// Saved on this Mac only. Returns the updated favourites.
    public func setFavourite(_ kind: FavouriteKind, id: Int,
                             favourite: Bool) async throws
        -> FavouritesResponse {
        try await post("/v1/local/user/favourites", body: [
            "kind": kind.rawValue, "id": id, "favourite": favourite,
        ], timeout: 15)
    }

    public func playHistory(limit: Int = 100) async throws
        -> PlayHistoryResponse {
        try await get(
            "/v1/local/user/history",
            query: [URLQueryItem(name: "limit", value: String(limit))],
        )
    }

    public func clearPlayHistory() async throws -> PlayHistoryResponse {
        try await post("/v1/local/user/history/clear", body: [:], timeout: 15)
    }

    public func selectionPreview(deviceTrackID: Int) async throws
        -> SelectionPreviewResponse {
        try await get("/v1/local/selection-preview/\(deviceTrackID)")
    }

    public func trackByDeviceID(_ deviceTrackID: Int) async throws
        -> TrackSummary {
        try await get("/v1/local/tracks/by-device/\(deviceTrackID)")
    }

    public func startService() async throws -> ServiceStatusResponse {
        try await post("/v1/service/start", body: [:], timeout: 60)
    }

    public func warmStorage(readinessTimeout: Double = 8.0) async throws
        -> StorageReadinessResponse {
        try await post(
            "/v1/service/ready",
            body: ["readiness_timeout": readinessTimeout],
            timeout: 30,
        )
    }

    public func shutdownService() async throws -> ServiceStatusResponse {
        try await post("/v1/service/shutdown", body: [:], timeout: 30)
    }

    public func serviceStatus() async throws -> ServiceStatusResponse {
        try await get("/v1/status")
    }

    public func nowPlaying() async throws -> NowPlayingResponse {
        try await get("/v1/now-playing")
    }

    public func capabilities() async throws -> CapabilitiesResponse {
        try await get("/v1/capabilities")
    }

    public func uncertainty() async throws -> UncertaintyResponse {
        try await get("/v1/uncertainty")
    }

    /// Records the owner's decision for one blocking uncertain write in the
    /// local journal. Never sends or replays a playback command.
    public func reconcileUncertainty(_ resolution: UncertaintyResolution)
        async throws -> ReconcileUncertaintyResponse {
        try await post(
            "/v1/uncertainty/reconcile",
            body: resolution.requestBody, timeout: 15,
        )
    }

    /// Finishes an interrupted local journal commit for an outcome that is
    /// already decided. Never sends or replays a playback command.
    public func recoverPendingCommit(intentID: String) async throws
        -> RecoverPendingCommitResponse {
        try await post(
            "/v1/uncertainty/recover-commit",
            body: ["intent_id": intentID], timeout: 15,
        )
    }

    public func play(requestID: String) async throws -> CommandResultResponse {
        try await post("/v1/commands/play", body: ["request_id": requestID], timeout: 30)
    }

    public func pause(requestID: String) async throws -> CommandResultResponse {
        try await post("/v1/commands/pause", body: ["request_id": requestID], timeout: 30)
    }

    public func next(requestID: String) async throws -> CommandResultResponse {
        try await post("/v1/commands/next", body: ["request_id": requestID], timeout: 30)
    }

    public func previous(requestID: String) async throws -> CommandResultResponse {
        try await post("/v1/commands/previous", body: ["request_id": requestID], timeout: 30)
    }

    public func seek(positionMs: Int, trackID: Int,
                     requestID: String) async throws
        -> CommandResultResponse {
        try await post("/v1/commands/seek", body: [
            "position_ms": positionMs,
            "expected_track_id": trackID,
            "request_id": requestID,
        ], timeout: 30)
    }

    public func select(preview: SelectionPreviewResponse,
                       requestID: String) async throws -> CommandResultResponse {
        try await post("/v1/commands/select", body: [
            "context": "all_songs",
            "position": preview.allSongsPosition,
            "expected_title": preview.title,
            "expected_id": preview.deviceTrackId,
            "expected_total": preview.allSongsTotal,
            "expected_generation_id": preview.generationId,
            "fast": true,
            "fallback_to_full": false,
            "reject_current_track": true,
            "readiness_timeout": 20.0,
            "request_id": requestID,
        ], timeout: 300)
    }

    public func selectVerified(track: TrackSummary,
                               preview: SelectionPreviewResponse,
                               requestID: String) async throws
        -> CommandResultResponse {
        try await post("/v1/app/select", body: [
            "expected_generation_id": preview.generationId,
            "expected_profile_key": preview.deviceProfileKey,
            "expected_device_track_id": preview.deviceTrackId,
            "expected_title": preview.title,
            "expected_total": preview.allSongsTotal,
            "readiness_timeout": 20.0,
            "request_id": requestID,
        ], timeout: 300)
    }

    public func commandOutcome(requestID: String) async throws
        -> DurableCommandOutcomeResponse? {
        do {
            let value: DurableCommandOutcomeResponse = try await get(
                "/v1/commands/\(requestID)", timeout: 5,
            )
            return value
        } catch let error as StreamSR11APIError {
            if case .server(let status, _, _) = error, status == 404 {
                return nil
            }
            throw error
        }
    }

    public func scanStatus() async throws -> LibraryScanStatus {
        try await get("/v1/local/scan")
    }

    /// Starting may first wait for a dead connection to close.
    public func startScan(host: String) async throws -> LibraryScanStatus {
        try await post("/v1/local/scan", body: ["host": host], timeout: 30)
    }

    /// Accepts a new address if the SR11 there holds the saved library.
    public func checkAddress(host: String) async throws -> LibraryScanStatus {
        try await post("/v1/local/scan/address", body: ["host": host], timeout: 30)
    }

    /// Listens for up to about 30 seconds. Nothing is sent to the SR11.
    public func findSR11() async throws -> SR11Search {
        try await post("/v1/local/find", body: [:], timeout: 45)
    }

    public func cancelScan() async throws -> LibraryScanStatus {
        try await post("/v1/local/scan/cancel", body: [:], timeout: 15)
    }

    public func enrichmentCoverage() async throws -> ArtworkCoverage {
        try await get("/v1/local/enrichment/coverage")
    }

    public func missingArtwork(limit: Int = 100) async throws
        -> MissingArtworkResponse {
        try await get(
            "/v1/local/enrichment/missing",
            query: [URLQueryItem(name: "limit", value: String(limit))],
        )
    }

    /// Search terms the owner typed; empty values mean "use the catalogue".
    static func searchTermsBody(title: String?, artist: String?) -> [String: Any] {
        var body: [String: Any] = [:]
        if let title = title?.trimmingCharacters(in: .whitespacesAndNewlines),
           !title.isEmpty {
            body["title"] = title
        }
        if let artist = artist?.trimmingCharacters(in: .whitespacesAndNewlines),
           !artist.isEmpty {
            body["artist"] = artist
        }
        return body
    }

    public func findArtwork(albumID: Int, title: String? = nil,
                            artist: String? = nil) async throws -> EnrichmentMatch {
        try await post(
            "/v1/local/enrichment/albums/\(albumID)/find",
            body: Self.searchTermsBody(title: title, artist: artist),
            timeout: 90,
        )
    }

    public func applyArtwork(albumID: Int, candidateID: String,
                             title: String? = nil,
                             artist: String? = nil) async throws
        -> EnrichmentResult {
        var body = Self.searchTermsBody(title: title, artist: artist)
        body["candidate_id"] = candidateID
        return try await post(
            "/v1/local/enrichment/albums/\(albumID)/apply",
            body: body, timeout: 90,
        )
    }

    public func albumLookup(albumID: Int) async throws -> AlbumLookupInfo {
        try await get("/v1/local/enrichment/albums/\(albumID)")
    }

    public func removeArtwork(albumID: Int, reject: Bool) async throws
        -> RemoveArtworkResponse {
        try await post(
            "/v1/local/enrichment/albums/\(albumID)/remove",
            body: ["reject": reject], timeout: 30,
        )
    }

    public func rejectArtworkCandidate(albumID: Int, candidateID: String,
                                       releaseGroupID: String?) async throws
        -> AlbumLookupInfo {
        var body: [String: Any] = ["candidate_id": candidateID]
        if let releaseGroupID, !releaseGroupID.isEmpty {
            body["release_group_id"] = releaseGroupID
        }
        return try await post(
            "/v1/local/enrichment/albums/\(albumID)/reject",
            body: body, timeout: 30,
        )
    }

    public func setArtworkLookupSkipped(albumID: Int, skip: Bool) async throws
        -> AlbumLookupInfo {
        try await post(
            "/v1/local/enrichment/albums/\(albumID)/skip",
            body: ["skip": skip], timeout: 30,
        )
    }

    public func clearArtworkRejections(albumID: Int) async throws
        -> AlbumLookupInfo {
        try await post(
            "/v1/local/enrichment/albums/\(albumID)/clear-rejections",
            body: [:], timeout: 30,
        )
    }

    /// The saved copy only; this never goes online.
    public func albumInfo(albumID: Int) async throws -> AlbumInfoAnswer {
        try await get("/v1/local/album-info/\(albumID)")
    }

    /// Looks the album up online and saves the result on this Mac.
    public func lookUpAlbumInfo(albumID: Int, releaseGroupID: String? = nil,
                                refresh: Bool = false) async throws
        -> AlbumInfoAnswer {
        var body: [String: Any] = ["refresh": refresh]
        if let releaseGroupID { body["release_group_id"] = releaseGroupID }
        return try await post(
            "/v1/local/album-info/\(albumID)/lookup", body: body, timeout: 120,
        )
    }

    public func rejectAlbumInfo(albumID: Int) async throws -> AlbumInfoAnswer {
        try await post(
            "/v1/local/album-info/\(albumID)/reject", body: [:], timeout: 120,
        )
    }

    public func startEnrichment(albumIDs: [Int]? = nil, limit: Int? = nil,
                                autoAccept: Bool = true,
                                force: Bool = false) async throws
        -> EnrichmentJob {
        var body: [String: Any] = ["auto_accept": autoAccept, "force": force]
        if let albumIDs { body["album_ids"] = albumIDs }
        if let limit { body["limit"] = limit }
        return try await post(
            "/v1/local/enrichment/run", body: body, timeout: 30,
        )
    }

    public func enrichmentJob(id: String) async throws -> EnrichmentJob {
        try await get("/v1/local/enrichment/jobs/\(id)")
    }

    public func cancelEnrichmentJob(id: String) async throws -> EnrichmentJob {
        try await post(
            "/v1/local/enrichment/jobs/\(id)/cancel",
            body: [:], timeout: 15,
        )
    }

    public func uploadArtwork(albumID: Int, data: Data,
                              contentType: String = "image/png") async throws
        -> EnrichmentResult {
        var request = try makeRequest(
            path: "/v1/local/artwork/\(albumID)", query: [], timeout: 60,
        )
        request.httpMethod = "POST"
        request.setValue(contentType, forHTTPHeaderField: "Content-Type")
        request.httpBody = data
        return try await perform(request)
    }

    /// The queue, or `known` itself when nothing has changed since.
    public func queueSnapshot(
        unless known: QueueSnapshot? = nil,
    ) async throws -> QueueSnapshot {
        guard let known else { return try await get("/v1/queue") }
        let poll: QueuePoll = try await get(
            "/v1/queue", query: [URLQueryItem(name: "unless", value: known.tag)],
        )
        switch poll {
        case .unchanged: return known
        case .changed(let snapshot): return snapshot
        }
    }

    public func queuePlayAlbum(
        albumID: Int,
        startDeviceTrackID: Int? = nil,
        expectedGenerationID: Int? = nil,
        expectedProfileKey: String? = nil,
        expectedStartTitle: String? = nil,
    ) async throws -> QueueSnapshot {
        var body: [String: Any] = ["album_id": albumID]
        if let startDeviceTrackID {
            body["start_device_track_id"] = startDeviceTrackID
        }
        if let expectedGenerationID {
            body["expected_generation_id"] = expectedGenerationID
        }
        if let expectedProfileKey {
            body["expected_profile_key"] = expectedProfileKey
        }
        if let expectedStartTitle {
            body["expected_start_title"] = expectedStartTitle
        }
        return try await post(
            "/v1/queue/play-album", body: body, timeout: 90,
        )
    }

    public func queuePlayEntry(entryID: String) async throws -> QueueSnapshot {
        try await post(
            "/v1/queue/play-entry", body: ["entry_id": entryID],
            timeout: 90,
        )
    }

    public func queuePlay() async throws -> QueueSnapshot {
        try await post("/v1/queue/play", body: [:], timeout: 90)
    }

    public func queueAddAlbum(
        albumID: Int,
        position: Int? = nil,
        expectedGenerationID: Int? = nil,
        expectedProfileKey: String? = nil,
    ) async throws -> QueueSnapshot {
        var body: [String: Any] = ["album_id": albumID]
        if let position { body["position"] = position }
        if let expectedGenerationID {
            body["expected_generation_id"] = expectedGenerationID
        }
        if let expectedProfileKey {
            body["expected_profile_key"] = expectedProfileKey
        }
        return try await post("/v1/queue/add-album", body: body)
    }

    public func queueAddTrack(
        deviceTrackID: Int,
        position: Int? = nil,
        expectedGenerationID: Int? = nil,
        expectedProfileKey: String? = nil,
        expectedTitle: String? = nil,
    ) async throws -> QueueSnapshot {
        var body: [String: Any] = ["device_track_id": deviceTrackID]
        if let position { body["position"] = position }
        if let expectedGenerationID {
            body["expected_generation_id"] = expectedGenerationID
        }
        if let expectedProfileKey {
            body["expected_profile_key"] = expectedProfileKey
        }
        if let expectedTitle {
            body["expected_title"] = expectedTitle
        }
        return try await post("/v1/queue/add-track", body: body)
    }

    public func queueRemove(entryID: String) async throws -> QueueSnapshot {
        try await post("/v1/queue/remove", body: ["entry_id": entryID])
    }

    public func queueReorder(entryID: String,
                             newIndex: Int) async throws -> QueueSnapshot {
        try await post(
            "/v1/queue/reorder",
            body: ["entry_id": entryID, "new_index": newIndex],
        )
    }

    public func queueClearUpcoming() async throws -> QueueSnapshot {
        try await post("/v1/queue/clear-upcoming", body: [:])
    }

    public func queueClear() async throws -> QueueSnapshot {
        try await post("/v1/queue/clear", body: [:])
    }

    public func queueDetach(message: String? = nil) async throws
        -> QueueSnapshot {
        var body: [String: Any] = [:]
        if let message { body["message"] = message }
        return try await post("/v1/queue/detach", body: body)
    }

    public func queueReplace(
        deviceTrackIDs: [Int],
        expectedGenerationID: Int? = nil,
        expectedProfileKey: String? = nil,
    ) async throws -> QueueSnapshot {
        var body: [String: Any] = ["device_track_ids": deviceTrackIDs]
        if let expectedGenerationID {
            body["expected_generation_id"] = expectedGenerationID
        }
        if let expectedProfileKey {
            body["expected_profile_key"] = expectedProfileKey
        }
        return try await post("/v1/queue/replace", body: body)
    }

    public func queueNext() async throws -> QueueSnapshot {
        try await post("/v1/queue/next", body: [:], timeout: 90)
    }

    public func queuePrevious() async throws -> QueueSnapshot {
        try await post("/v1/queue/previous", body: [:], timeout: 90)
    }

    public func queueShuffle(enabled: Bool) async throws -> QueueSnapshot {
        try await post(
            "/v1/queue/shuffle", body: ["enabled": enabled],
        )
    }

    public func queueRepeat(mode: String) async throws -> QueueSnapshot {
        try await post("/v1/queue/repeat", body: ["mode": mode])
    }

    public func artworkData(albumID: Int) async throws -> Data {
        let request = try makeRequest(
            path: "/v1/local/artwork/\(albumID)",
            query: [URLQueryItem(name: "size", value: "thumb")],
        )
        let (data, response) = try await session.data(for: request)
        guard let http = response as? HTTPURLResponse else {
            throw StreamSR11APIError.transport("The backend returned no response.")
        }
        guard (200..<300).contains(http.statusCode) else {
            let diagnostic = serverErrorMessage(
                status: http.statusCode, data: data,
            )
            throw StreamSR11APIError.server(
                status: http.statusCode,
                code: "artwork",
                message: diagnostic.message,
            )
        }
        return data
    }

    // --- DLNA servers on the home network ------------------------------

    /// Takes up to about 12 seconds when nothing answers.
    public func searchDlna() async throws -> DlnaSearchResponse {
        try await post("/v1/local/dlna/search", body: [:], timeout: 60)
    }

    public func browseDlna(server: String, objectID: String,
                           offset: Int) async throws -> DlnaPage {
        try await get("/v1/local/dlna/browse", query: [
            URLQueryItem(name: "server", value: server),
            URLQueryItem(name: "id", value: objectID),
            URLQueryItem(name: "offset", value: String(offset)),
        ], timeout: 45)
    }

    public func dlnaArt(_ key: String) async throws -> Data {
        let request = try makeRequest(
            path: "/v1/local/dlna/art",
            query: [URLQueryItem(name: "key", value: key)], timeout: 30,
        )
        let (data, response) = try await session.data(for: request)
        guard let http = response as? HTTPURLResponse,
              http.statusCode == 200 else {
            throw StreamSR11APIError.transport("The cover could not be read.")
        }
        return data
    }

    /// Saved on this Mac only. Returns the updated favourites.
    public func setDlnaFavourite(_ favourite: DlnaFavourite,
                                 saved: Bool) async throws -> FavouritesResponse {
        var body = favourite.body
        body["favourite"] = saved
        return try await post("/v1/local/user/favourites/dlna", body: body)
    }

    // --- saved playlists (this Mac only) ---------------------------------

    public func playlists() async throws -> PlaylistsResponse {
        try await get("/v1/local/user/playlists")
    }

    public func playlist(_ id: Int) async throws -> PlaylistDetail {
        try await get("/v1/local/user/playlists/\(id)")
    }

    public func createPlaylist(name: String,
                               with addition: PlaylistAddition = PlaylistAddition())
        async throws -> PlaylistDetail {
        var body = addition.body
        body["name"] = name
        return try await post("/v1/local/user/playlists", body: body)
    }

    public func renamePlaylist(_ id: Int, name: String) async throws -> PlaylistDetail {
        try await post("/v1/local/user/playlists/\(id)/rename", body: ["name": name])
    }

    public func deletePlaylist(_ id: Int) async throws -> PlaylistsResponse {
        try await post("/v1/local/user/playlists/\(id)/delete", body: [:])
    }

    public func addToPlaylist(_ id: Int, _ addition: PlaylistAddition)
        async throws -> PlaylistDetail {
        try await post("/v1/local/user/playlists/\(id)/add", body: addition.body)
    }

    public func removeFromPlaylist(_ id: Int, entry: Int) async throws -> PlaylistDetail {
        try await post("/v1/local/user/playlists/\(id)/remove", body: ["entry": entry])
    }

    public func movePlaylistSong(_ id: Int, entry: Int, to index: Int)
        async throws -> PlaylistDetail {
        try await post("/v1/local/user/playlists/\(id)/move",
                       body: ["entry": entry, "index": index])
    }

    public func dlnaPlayer() async throws -> DlnaPlayerStatus {
        try await get("/v1/local/dlna/player")
    }

    public func dlnaQueue() async throws -> DlnaQueue {
        try await get("/v1/local/dlna/player/queue")
    }

    /// Finding the SR11 and reading a long list first can take a while.
    public func dlnaPlayer(_ command: DlnaCommand) async throws -> DlnaPlayerStatus {
        try await post("/v1/local/dlna/player/\(command.name)",
                       body: command.body, timeout: 90)
    }

    private func get<T: Decodable>(_ path: String,
                                   query: [URLQueryItem] = [],
                                   timeout: TimeInterval = 15) async throws -> T {
        try await perform(try makeRequest(path: path, query: query,
                                          timeout: timeout))
    }

    private func post<T: Decodable>(_ path: String,
                                    body: [String: Any],
                                    timeout: TimeInterval = 30) async throws -> T {
        var request = try makeRequest(path: path, query: [], timeout: timeout)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        do {
            request.httpBody = try JSONSerialization.data(withJSONObject: body)
        } catch {
            throw StreamSR11APIError.transport("The request could not be encoded.")
        }
        return try await perform(request)
    }

    private func perform<T: Decodable>(_ request: URLRequest) async throws -> T {
        let data: Data
        let response: URLResponse
        do {
            (data, response) = try await session.data(for: request)
        } catch {
            throw StreamSR11APIError.transport(error.localizedDescription)
        }
        guard let http = response as? HTTPURLResponse else {
            throw StreamSR11APIError.transport("The backend returned no response.")
        }
        guard (200..<300).contains(http.statusCode) else {
            let diagnostic = serverErrorMessage(
                status: http.statusCode, data: data,
            )
            throw StreamSR11APIError.server(
                status: http.statusCode,
                code: diagnostic.code,
                message: diagnostic.message,
            )
        }
        do {
            return try decoder.decode(T.self, from: data)
        } catch {
            throw StreamSR11APIError.decoding(error.localizedDescription)
        }
    }

    private func serverErrorMessage(status: Int, data: Data)
        -> (code: String, message: String) {
        if let body = try? decoder.decode(APIErrorBody.self, from: data) {
            return (body.error, body.message)
        }
        let reason = HTTPURLResponse.localizedString(forStatusCode: status)
        let text = String(data: data.prefix(512), encoding: .utf8)?
            .trimmingCharacters(in: .whitespacesAndNewlines)
        if let text, !text.isEmpty {
            return (
                "http_error",
                "The backend returned HTTP \(status) \(reason): \(text)",
            )
        }
        return (
            "http_error",
            "The backend returned HTTP \(status) \(reason) with no JSON error body.",
        )
    }

    private func makeRequest(path: String,
                             query: [URLQueryItem],
                             timeout: TimeInterval = 15) throws -> URLRequest {
        guard var components = URLComponents(
            url: baseURL, resolvingAgainstBaseURL: false,
        ) else {
            throw StreamSR11APIError.invalidURL
        }
        components.path = path
        components.queryItems = query.isEmpty ? nil : query
        guard let url = components.url else {
            throw StreamSR11APIError.invalidURL
        }
        var request = URLRequest(url: url)
        request.httpMethod = "GET"
        request.timeoutInterval = timeout
        request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        return request
    }
}
